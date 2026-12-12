from collections.abc import Iterator
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from importlib.resources import files
from os import environ
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

from pydantic import BaseModel, Field, field_validator
from skyfield.api import EarthSatellite, load_file
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.detection import DetectionEstimate, estimate_dark_sky_detection
from callisto.astronomy.orbit import (
    Observer,
    Planet,
    VisibilityWindow,
    moon_conditions,
    planet_observation,
    planetary_visibility_windows,
    satellite_observation,
    satellite_windows,
    solar_direction,
    venus_visibility_windows,
)
from callisto.astronomy.photometry import ISSBrightness, Photometry, estimate_iss_brightness, estimate_photometry
from callisto.astronomy.twilight import TwilightReference, estimate_twilight_reference
from callisto.conditions.scoring import Observability, lunar_glare, score_window
from callisto.conditions.weather import (
    CloudHour, ForecastDataError, choose_cloud_segment, cloud_factor, scored_interval, surface_visibility,
)
from callisto.planning.eclipses import EclipseEvent, local_eclipses
from callisto.planning.highlights import PlanetHighlight, PlanetStory, find_highlights
from callisto.planning.meteor_showers import MeteorShowerEvent, meteor_showers
from callisto.planning.venus_timing import VenusTimingComparison, compare_venus_twilight_times
from callisto.providers.celestrak import OrbitalDataError, parse_iss_csv
from callisto.providers.iss_cache import iss_cache_path, iss_valid_interval, schedule_iss_refresh
from callisto.providers.open_meteo import ForecastUnavailableError, fetch_cloud_forecast
from callisto.providers.skyglow import artificial_skyglow

_NOON = time(12)
_OVERNIGHT_CUTOFF = time(6)
_TIMEZONES = available_timezones() - {"Factory", "localtime"}
_PLANET_VIEWING_DURATION = timedelta(minutes=2)
_MIN_VIEWING_DURATION = {"ISS": timedelta(seconds=10), "Venus": _PLANET_VIEWING_DURATION}
Target = Literal["ISS"] | Planet


class TonightRequest(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str = Field(max_length=100)
    night: Literal["auto", "tonight", "previous"] = "auto"
    include_additional_planets: bool = False
    include_highlights: bool = False

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        if value not in _TIMEZONES:
            raise ValueError("Use an IANA time zone such as Europe/London")
        return value


class CloudPoint(BaseModel):
    time: datetime
    cloud_pct: int
    factor: float | None = None


class ViewingEvent(BaseModel):
    target: Target
    window_start: datetime
    window_end: datetime
    look_time: datetime
    azimuth_deg: float
    elevation_deg: float
    cloud_status: Literal["available", "incomplete", "unavailable"]
    cloud_factor: float | None
    look_cloud_factor: float | None
    observability: Observability
    hourly_clouds: list[CloudPoint] = Field(default_factory=list)
    photometry: Photometry | None = None
    iss_brightness: ISSBrightness | None = None
    detection: DetectionEstimate | None = None
    twilight_reference: TwilightReference | None = None
    venus_timing: VenusTimingComparison | None = None
    nearby_available: bool = False
    scored_from: datetime | None = Field(default=None, exclude=True)


class TonightResponse(BaseModel):
    observing_date: date
    timezone: str
    iss_status: Literal["ready", "stale", "unavailable", "not_checked"]
    iss_epoch: datetime | None
    events: list[ViewingEvent]
    nearby_available: bool = False
    highlights: list[PlanetHighlight] | None = None
    planet_stories: list[PlanetStory] = Field(default_factory=list)
    meteor_showers: list[MeteorShowerEvent] = Field(default_factory=list)
    eclipses: list[EclipseEvent] = Field(default_factory=list)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def open_ephemeris() -> SpiceKernel:
    return load_file(str(files("skyfield_data").joinpath("data/de421.bsp")))


def forecast_tonight(selection: TonightRequest) -> TonightResponse:
    with closing(forecast_updates(selection)) as updates:
        forecast = next(updates)
        return next(updates, forecast)


def forecast_updates(selection: TonightRequest) -> Iterator[TonightResponse]:
    now = utc_now()
    zone = ZoneInfo(selection.timezone)
    local_now = now.astimezone(zone)
    observing_date = local_now.date()
    if selection.night == "previous" or (
        selection.night == "auto" and local_now.time() < _OVERNIGHT_CUTOFF
    ):
        observing_date -= timedelta(days=1)
    start = max(now, datetime.combine(observing_date, _NOON, zone).astimezone(timezone.utc))
    end = datetime.combine(observing_date + timedelta(days=1), _NOON, zone).astimezone(timezone.utc)
    if end <= start:
        yield TonightResponse(
            observing_date=observing_date, timezone=selection.timezone,
            iss_status="not_checked", iss_epoch=None, events=[],
            highlights=[] if selection.include_highlights else None,
        )
        return

    observer = Observer(selection.latitude, selection.longitude)

    iss_status = "unavailable"
    iss_epoch = None
    satellite = None
    windows: list[tuple[Target, VisibilityWindow]] = []
    with closing(open_ephemeris()) as ephemeris:
        if selection.include_additional_planets:
            planets = planetary_visibility_windows(observer, start, end, ephemeris)
            windows.extend((planet, window) for planet, options in planets.items() for window in options)
        else:
            windows.extend(("Venus", window) for window in venus_visibility_windows(
                observer, start, end, ephemeris,
            ))
        cache_file = iss_cache_path()
        try:
            satellite = parse_iss_csv(cache_file.read_bytes())
        except (OrbitalDataError, OSError):
            if "fixtures" not in cache_file.parts and "tests" not in cache_file.parts:
                schedule_iss_refresh(cache_file)
        else:
            iss_epoch = satellite.epoch.utc_datetime()
            valid_interval = iss_valid_interval(iss_epoch, now, start, end)
            if valid_interval is None:
                iss_status = "stale"
                if "fixtures" not in cache_file.parts and "tests" not in cache_file.parts:
                    schedule_iss_refresh(cache_file)
            else:
                try:
                    passes = satellite_windows(satellite, observer, *valid_interval, ephemeris)
                except ValueError:
                    pass
                else:
                    iss_status = "ready"
                    windows.extend(("ISS", window) for window in passes)

        windows = [
            (target, window) for target, window in windows
            if window.end - window.start >= _MIN_VIEWING_DURATION.get(target, _PLANET_VIEWING_DURATION)
        ]
        showers = meteor_showers(observing_date, start, end, observer, ephemeris) if selection.include_highlights else []
        eclipses = local_eclipses(now, observer, ephemeris) if selection.include_highlights else []
        current_eclipses = [
            eclipse for eclipse in eclipses
            if eclipse.window_start is not None and eclipse.window_end is not None
            and start <= eclipse.window_start and eclipse.window_end <= end
        ]
        weather_windows = [(window.start, window.end) for _, window in windows]
        weather_windows.extend(
            (special.window_start, special.window_end) for special in [*showers, *current_eclipses]
            if special.window_start is not None and special.window_end is not None
        )
        forecast = None
        if weather_windows:
            try:
                forecast = fetch_cloud_forecast(
                    observer,
                    min(window_start for window_start, _ in weather_windows),
                    max(window_end for _, window_end in weather_windows),
                )
            except (ForecastDataError, ForecastUnavailableError):
                pass

        skyglow = artificial_skyglow(observer) if forecast and windows else None
        events = [
            evaluate_window(target, window, observer, ephemeris, satellite, forecast, skyglow)
            for target, window in windows
        ]
        for special in [*showers, *current_eclipses]:
            if special.window_start is not None and special.window_end is not None:
                special.cloud_factor = cloud_factor(special.window_start, special.window_end, forecast or [])
        events.sort(key=_event_rank)
        result = TonightResponse(
            observing_date=observing_date, timezone=selection.timezone,
            iss_status=iss_status, iss_epoch=iss_epoch, events=events, meteor_showers=showers,
            eclipses=eclipses,
        )
        yield result
        if selection.include_highlights:
            highlights = find_highlights(
                [(target, window) for target, window in windows if target != "ISS"],
                observer, ephemeris, forecast, skyglow,
            )
            yield result.model_copy(update={"highlights": highlights})


def evaluate_window(
    target: Target, window: VisibilityWindow, observer: Observer,
    ephemeris: SpiceKernel, satellite: EarthSatellite | None, forecast: list[CloudHour] | None,
    skyglow: float | None,
) -> ViewingEvent:
    hours = forecast or []
    factor = cloud_factor(window.start, window.end, hours)
    cloud_status = "unavailable" if forecast is None else "incomplete"
    if factor is not None:
        cloud_status = "available"
    minimum_duration = _MIN_VIEWING_DURATION.get(target, _PLANET_VIEWING_DURATION)
    look_time, look_factor, segment_start, segment_end = choose_cloud_segment(
        window.start, window.end, window.look_time, hours, minimum_duration,
    )
    interval_start, interval_end = scored_interval(segment_start, segment_end, look_time, minimum_duration)
    interval_cloud = cloud_factor(interval_start, interval_end, hours)
    interval_visibility = surface_visibility(interval_start, interval_end, hours)
    timing = None
    if target == "Venus" and interval_cloud is not None and interval_visibility is not None:
        timing = _compare_venus_weather_segment(
            observer, ephemeris, look_time, segment_start, segment_end, hours,
            (interval_cloud, interval_visibility),
        )
        if timing is not None and environ.get("CALLISTO_EXPERIMENTAL_VENUS_TIMING") == "1":
            look_time = timing.candidate_time
            timing.applied = True
            interval_start, interval_end = scored_interval(segment_start, segment_end, look_time, minimum_duration)
            look_factor = cloud_factor(look_time, look_time + timedelta(microseconds=1), hours)
    position = window.position
    target_magnitude = None
    iss_brightness = None
    if target != "ISS":
        direction, target_magnitude = planet_observation(target, observer, look_time, ephemeris)
        if look_time != window.look_time:
            position = direction
    else:
        assert satellite is not None
        direction, slant_range, phase = satellite_observation(satellite, observer, look_time, ephemeris)
        if look_time != window.look_time:
            position = direction
        if phase is not None:
            iss_brightness = estimate_iss_brightness(slant_range, phase)
            if iss_brightness is not None:
                target_magnitude = iss_brightness.nominal_v_mag_above_atmosphere
    moon, illuminated = moon_conditions(observer, look_time, ephemeris)
    separation = position.separation_deg(moon)
    penalty = lunar_glare(moon.elevation_deg, illuminated, separation)
    observability = score_window(
        position.elevation_deg, interval_cloud,
        penalty, separation, visibility_m=interval_visibility,
        skyglow_mcd_m2=skyglow,
    )
    photometry = estimate_photometry(
        position.elevation_deg, moon.elevation_deg, illuminated, separation,
        target_v_mag=target_magnitude, artificial_zenith_mcd_m2=skyglow,
    )
    detection = None
    sun = solar_direction(observer, look_time, ephemeris)
    twilight_reference = estimate_twilight_reference(
        sun.elevation_deg, sun.azimuth_deg, position.elevation_deg, position.azimuth_deg,
    )
    if target != "ISS":
        detection = estimate_dark_sky_detection(
            photometry, position.elevation_deg, sun.elevation_deg,
        )
    hourly_clouds = [
        CloudPoint(
            time=hour.start,
            cloud_pct=round((1 - hour.factor) * 100),
            factor=hour.factor,
        )
        for hour in hours
        if hour.factor is not None
        and hour.start + timedelta(hours=1) > window.start
        and hour.start < window.end
    ]
    return ViewingEvent(
        target=target,
        window_start=window.start,
        window_end=window.end,
        look_time=look_time,
        azimuth_deg=position.azimuth_deg,
        elevation_deg=position.elevation_deg,
        cloud_status=cloud_status,
        cloud_factor=factor,
        look_cloud_factor=look_factor,
        observability=observability,
        hourly_clouds=hourly_clouds,
        photometry=photometry,
        iss_brightness=iss_brightness,
        detection=detection,
        twilight_reference=twilight_reference,
        venus_timing=timing,
        scored_from=interval_start,
    )


def _compare_venus_weather_segment(
    observer: Observer,
    ephemeris: SpiceKernel,
    baseline: datetime,
    segment_start: datetime,
    segment_end: datetime,
    hours: list[CloudHour],
    baseline_weather: tuple[float, float],
) -> VenusTimingComparison | None:
    duration = _MIN_VIEWING_DURATION["Venus"]

    def has_equivalent_weather(instant: datetime) -> bool:
        start, end = scored_interval(segment_start, segment_end, instant, duration)
        return (cloud_factor(start, end, hours), surface_visibility(start, end, hours)) == baseline_weather

    return compare_venus_twilight_times(
        observer, ephemeris, baseline, segment_start + duration / 2, segment_end - duration / 2,
        has_equivalent_weather,
    )


def _event_rank(event: ViewingEvent) -> tuple[int, int, datetime, str, datetime]:
    score = event.observability.score
    evidence_order = {"complete": 0, "partial": 1, "unavailable": 3}
    rank_group = 2 if score == 0 else evidence_order[event.observability.data_status]
    return (rank_group, -(score or 0),
            event.window_start, event.target, event.window_end)
