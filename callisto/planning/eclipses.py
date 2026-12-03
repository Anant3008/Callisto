from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Literal

import astronomy
from pydantic import BaseModel, Field
from skyfield.almanac import find_discrete, risings_and_settings
from skyfield.api import load, wgs84
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.orbit import Observer

_TIMESCALE = load.timescale(builtin=True)
_PREVIEW = timedelta(days=90)
_DAY = timedelta(days=1)
_SOURCES = {
    "solar": "https://eclipse.gsfc.nasa.gov/solar.html",
    "lunar": "https://eclipse.gsfc.nasa.gov/lunar.html",
}


class EclipseEvent(BaseModel):
    kind: Literal["solar", "lunar"]
    name: str
    maximum: datetime
    source_url: str
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    local_status: Literal["visible", "not_visible"] | None = None
    local_phase: str | None = None
    local_maximum: datetime | None = None
    obscuration: float | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    cloud_factor: float | None = None
    partial_minutes: float = Field(default=0, exclude=True)
    total_minutes: float = Field(default=0, exclude=True)


def _time(utc: datetime) -> astronomy.Time:
    return astronomy.Time.Make(utc.year, utc.month, utc.day, utc.hour, utc.minute, utc.second + utc.microsecond / 1e6)


def _utc(at: astronomy.Time) -> datetime:
    return at.Utc().replace(tzinfo=timezone.utc)


@lru_cache(maxsize=4)
def _calendar(day: date) -> tuple[EclipseEvent, ...]:
    start = datetime.combine(day, time.min, timezone.utc)
    search = _time(start - _DAY)
    end = start + _PREVIEW + _DAY
    events = []
    solar = astronomy.SearchGlobalSolarEclipse(search)
    while _utc(solar.peak) < end:
        events.append(EclipseEvent(
            kind="solar", name=f"{solar.kind.name} solar eclipse",
            maximum=_utc(solar.peak), source_url=_SOURCES["solar"],
        ))
        solar = astronomy.NextGlobalSolarEclipse(solar.peak)
    lunar = astronomy.SearchLunarEclipse(search)
    while _utc(lunar.peak) < end:
        peak = _utc(lunar.peak)
        span = timedelta(minutes=lunar.sd_penum)
        events.append(EclipseEvent(
            kind="lunar", name=f"{lunar.kind.name} lunar eclipse",
            maximum=peak, source_url=_SOURCES["lunar"],
            starts_at=peak - span, ends_at=peak + span,
            partial_minutes=lunar.sd_partial, total_minutes=lunar.sd_total,
        ))
        lunar = astronomy.NextLunarEclipse(lunar.peak)
    return tuple(sorted(events, key=lambda event: event.maximum))


def worldwide_eclipses(now: datetime) -> list[EclipseEvent]:
    return [
        event for event in _calendar(now.date())
        if (event.ends_at or event.maximum).date() >= now.date()
        and event.maximum <= now + _PREVIEW
    ]


def _visible_window(
    first: datetime, last: datetime, peak: datetime, body: str, site, ephemeris: SpiceKernel,
) -> tuple[datetime, datetime] | None:
    # shortcut: geometric center horizon, replace with a terrain model if available.
    above_horizon = risings_and_settings(ephemeris, ephemeris[body], site, horizon_degrees=0)
    t0, t1 = _TIMESCALE.from_datetimes([first, last])
    crossings, states = find_discrete(t0, t1, above_horizon)
    visible = bool(above_horizon(t0))
    edge = first
    windows = []
    for crossing, after in zip([*crossings.utc_datetime(), last], [*states, False], strict=True):
        if visible and crossing > edge:
            windows.append((edge, crossing))
        edge, visible = crossing, bool(after)
    return max(windows, key=lambda window: (window[0] <= peak <= window[1], window[1] - window[0]), default=None)


def local_eclipses(now: datetime, observer: Observer, ephemeris: SpiceKernel) -> list[EclipseEvent]:
    site = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    solar_site = astronomy.Observer(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    results = []
    for event in worldwide_eclipses(now):
        peak = event.maximum
        obscuration = None
        if event.kind == "solar":
            local = astronomy.SearchLocalSolarEclipse(_time(peak - _DAY), solar_site)
            local_peak = _utc(local.peak.time)
            if abs(local_peak - peak) >= _DAY:
                results.append(event.model_copy(update={"local_status": "not_visible"}))
                continue
            peak = local_peak
            first, last = _utc(local.partial_begin.time), _utc(local.partial_end.time)
            window = _visible_window(first, last, peak, "sun", site, ephemeris)
            phase = "partial"
            if window and local.total_begin and local.total_end:
                if window[0] < _utc(local.total_end.time) and window[1] > _utc(local.total_begin.time):
                    phase = local.kind.name.lower()
            obscuration = local.obscuration
        else:
            assert event.starts_at is not None and event.ends_at is not None
            window = _visible_window(event.starts_at, event.ends_at, peak, "moon", site, ephemeris)
            phase = "penumbral"
            if window:
                for name, minutes in (("total", event.total_minutes), ("partial", event.partial_minutes)):
                    span = timedelta(minutes=minutes)
                    if minutes and window[0] < peak + span and window[1] > peak - span:
                        phase = name
                        break
        if window is None:
            results.append(event.model_copy(update={"local_status": "not_visible"}))
            continue
        maximum_visible = window[0] <= peak <= window[1]
        results.append(event.model_copy(update={
            "local_status": "visible", "local_phase": phase,
            "window_start": window[0], "window_end": window[1],
            "local_maximum": peak if maximum_visible else None,
            "obscuration": obscuration if maximum_visible else None,
        }))
    return results
