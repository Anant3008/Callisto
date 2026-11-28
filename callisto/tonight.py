from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from importlib.resources import files
from typing import Literal
from zoneinfo import ZoneInfo, available_timezones

from pydantic import BaseModel, Field, field_validator
from skyfield.api import EarthSatellite, load_file
from skyfield.jpllib import SpiceKernel

from callisto.celestrak import OrbitalDataError, parse_iss_csv
from callisto.iss_cache import iss_cache_path
from callisto.open_meteo import ForecastUnavailableError, fetch_cloud_forecast
from callisto.orbit import (
    Observer,
    VisibilityWindow,
    moon_conditions,
    satellite_direction,
    satellite_windows,
    venus_position,
    venus_visibility_windows,
)
from callisto.scoring import Observability, lunar_glare, score_window
from callisto.skyglow import artificial_skyglow
from callisto.weather import CloudHour, ForecastDataError, cloud_factor, cloud_recommendation, surface_visibility

_NOON = time(12)
_OVERNIGHT_CUTOFF = time(6)
_TIMEZONES = available_timezones() - {"Factory", "localtime"}
_MAX_ISS_EPOCH_DISTANCE = timedelta(days=3)
_MIN_VIEWING_DURATION = {"ISS": timedelta(seconds=10), "Venus": timedelta(minutes=2)}


class TonightRequest(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str = Field(max_length=100)
    night: Literal["auto", "tonight", "previous"] = "auto"

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        if value not in _TIMEZONES:
            raise ValueError("Use an IANA time zone such as Europe/London")
        return value


class ViewingEvent(BaseModel):
    target: Literal["ISS", "Venus"]
    window_start: datetime
    window_end: datetime
    look_time: datetime
    azimuth_deg: float
    elevation_deg: float
    cloud_status: Literal["available", "incomplete", "unavailable"]
    cloud_factor: float | None
    look_cloud_factor: float | None
    observability: Observability
    nearby_available: bool = False
    scored_from: datetime | None = Field(default=None, exclude=True)


class TonightResponse(BaseModel):
    observing_date: date
    timezone: str
    iss_status: Literal["ready", "stale", "unavailable", "not_checked"]
    iss_epoch: datetime | None
    events: list[ViewingEvent]
    nearby_available: bool = False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def open_ephemeris() -> SpiceKernel:
    return load_file(str(files("skyfield_data").joinpath("data/de421.bsp")))


def forecast_tonight(selection: TonightRequest) -> TonightResponse:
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
        return TonightResponse(
            observing_date=observing_date, timezone=selection.timezone,
            iss_status="not_checked", iss_epoch=None, events=[],
        )

    observer = Observer(selection.latitude, selection.longitude)

    iss_status = "unavailable"
    iss_epoch = None
    satellite = None
    windows: list[tuple[Literal["ISS", "Venus"], VisibilityWindow]] = []
    with closing(open_ephemeris()) as ephemeris:
        windows.extend(("Venus", window) for window in venus_visibility_windows(
            observer, start, end, ephemeris
        ))
        try:
            satellite = parse_iss_csv(iss_cache_path().read_bytes())
        except (OrbitalDataError, OSError):
            pass
        else:
            iss_epoch = satellite.epoch.utc_datetime()
            if max(abs(start - iss_epoch), abs(end - iss_epoch)) > _MAX_ISS_EPOCH_DISTANCE:
                iss_status = "stale"
            else:
                try:
                    passes = satellite_windows(satellite, observer, start, end, ephemeris)
                except ValueError:
                    pass
                else:
                    iss_status = "ready"
                    windows.extend(("ISS", window) for window in passes)

        forecast = None
        if windows:
            try:
                forecast = fetch_cloud_forecast(
                    observer,
                    min(window.start for _, window in windows),
                    max(window.end for _, window in windows),
                )
            except (ForecastDataError, ForecastUnavailableError):
                pass

        skyglow = artificial_skyglow(observer) if forecast and windows else None
        events = [
            evaluate_window(target, window, observer, ephemeris, satellite, forecast, skyglow)
            for target, window in windows
        ]
    events.sort(key=_event_rank)
    return TonightResponse(
        observing_date=observing_date, timezone=selection.timezone,
        iss_status=iss_status, iss_epoch=iss_epoch, events=events,
    )


def evaluate_window(
    target: Literal["ISS", "Venus"], window: VisibilityWindow, observer: Observer,
    ephemeris: SpiceKernel, satellite: EarthSatellite | None, forecast: list[CloudHour] | None,
    skyglow: float | None,
) -> ViewingEvent:
    hours = forecast or []
    factor = cloud_factor(window.start, window.end, hours)
    cloud_status = "unavailable" if forecast is None else "incomplete"
    if factor is not None:
        cloud_status = "available"
    look_time, look_factor, interval_start, interval_end = cloud_recommendation(
        window.start, window.end, window.look_time, hours, _MIN_VIEWING_DURATION[target]
    )
    position = window.position
    if look_time != window.look_time:
        if target == "Venus":
            position = venus_position(observer, look_time, ephemeris)
        else:
            assert satellite is not None
            position = satellite_direction(satellite, observer, look_time)
    moon, illuminated = moon_conditions(observer, look_time, ephemeris)
    separation = position.separation_deg(moon)
    penalty = lunar_glare(moon.elevation_deg, illuminated, separation)
    observability = score_window(
        position.elevation_deg, cloud_factor(interval_start, interval_end, hours),
        penalty, separation, visibility_m=surface_visibility(interval_start, interval_end, hours),
        skyglow_mcd_m2=skyglow,
    )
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
        scored_from=interval_start,
    )


def _event_rank(event: ViewingEvent) -> tuple[int, int, datetime, str, datetime]:
    score = event.observability.score
    evidence_order = {"complete": 0, "partial": 1, "unavailable": 3}
    rank_group = 2 if score == 0 else evidence_order[event.observability.data_status]
    return (rank_group, -(score or 0),
            event.window_start, event.target, event.window_end)
