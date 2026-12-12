from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import groupby

import astronomy
from pydantic import BaseModel
from skyfield.api import Star, load, wgs84
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.orbit import Observer

_TIMESCALE = load.timescale(builtin=True)
_STEP = timedelta(minutes=15)
_PREVIEW = timedelta(days=45)
_SOURCE = "https://www.imo.net/files/meteor-shower/cal2027.pdf#page=25"
_ECLIPTIC_J2000 = astronomy.Rotation_EQJ_ECL()


@dataclass(frozen=True)
class Shower:
    name: str
    peak_longitude_deg: float
    days_before_peak: int
    days_after_peak: int
    ra_deg: float
    dec_deg: float


# Nominal annual peaks and radiants from the IMO 2027 Working List.
# shortcut: approximate activity bounds and fixed radiants; use annual predictions for outbursts or drift.
_SHOWERS = (
    Shower("Quadrantids", 283.15, 7, 8, 230, 49),
    Shower("Lyrids", 32.32, 9, 7, 271, 34),
    Shower("Eta Aquariids", 45.5, 17, 22, 338, -1),
    Shower("Perseids", 140.0, 27, 11, 48, 58),
    Shower("Orionids", 208.0, 20, 16, 95, 16),
    Shower("Leonids", 235.27, 12, 12, 152, 22),
    Shower("Geminids", 262.2, 10, 6, 112, 33),
    Shower("Ursids", 270.7, 6, 3, 217, 76),
)


def _solar_longitude(at: astronomy.Time) -> float:
    sun = astronomy.GeoVector(astronomy.Body.Sun, at, True)
    return astronomy.SphereFromVector(astronomy.RotateVector(_ECLIPTIC_J2000, sun)).lon


def _longitude_offset(target: float, at: astronomy.Time) -> float:
    return (_solar_longitude(at) - target + 180) % 360 - 180


@lru_cache(maxsize=6)
def _annual_peaks(year: int) -> tuple[tuple[Shower, date], ...]:
    january = astronomy.Time.Make(year, 1, 1, 0, 0, 0)
    january_longitude = _solar_longitude(january)
    peaks = []
    for shower in _SHOWERS:
        target = shower.peak_longitude_deg
        estimate = january.AddDays((target - january_longitude) % 360 * 365.25 / 360)
        peak = astronomy.Search(_longitude_offset, target, estimate.AddDays(-8), estimate.AddDays(8), 60)
        if peak is not None:
            peaks.append((shower, peak.Utc().date()))
    return tuple(peaks)


def _nearby_peaks(day: date) -> list[tuple[Shower, date]]:
    # A January peak can already be active in December.
    return [
        (shower, peak)
        for year in range(max(1, day.year - 1), min(9999, day.year + 1) + 1)
        for shower, peak in _annual_peaks(year)
        if -shower.days_after_peak <= (peak - day).days <= _PREVIEW.days
    ]


class MeteorShowerEvent(BaseModel):
    name: str
    peak_night: date
    source_url: str = _SOURCE
    window_start: datetime | None = None
    window_end: datetime | None = None
    cloud_factor: float | None = None


def worldwide_showers(day: date) -> list[MeteorShowerEvent]:
    return [
        MeteorShowerEvent(name=shower.name, peak_night=peak)
        for shower, peak in _nearby_peaks(day)
    ]


def meteor_showers(
    night: date, start: datetime, end: datetime, observer: Observer, ephemeris: SpiceKernel,
) -> list[MeteorShowerEvent]:
    """List near-term calendar peaks and active showers with a local dark-sky window."""
    events = []
    peaks = _nearby_peaks(night)
    active = [(shower, peak) for shower, peak in peaks if (peak - night).days <= shower.days_before_peak]
    if active and start + _STEP <= end:
        samples = [start + index * _STEP for index in range((end - start) // _STEP + 1)]
        location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
        origin = (ephemeris["earth"] + location).at(_TIMESCALE.from_datetimes(samples))
        dark = origin.observe(ephemeris["sun"]).apparent().altaz()[0].degrees <= -18
        for shower, peak in active:
            radiant = Star(ra_hours=shower.ra_deg / 15, dec_degrees=shower.dec_deg)
            high = origin.observe(radiant).apparent().altaz()[0].degrees >= 20
            runs = (
                [index for index, _ in indices]
                for eligible, indices in groupby(enumerate(dark & high), key=lambda item: item[1])
                if eligible
            )
            longest = max(runs, key=len, default=[])
            if len(longest) >= 2:
                events.append(MeteorShowerEvent(
                    name=shower.name, peak_night=peak,
                    window_start=samples[longest[0]], window_end=samples[longest[-1]],
                ))
    events.extend(
        MeteorShowerEvent(name=shower.name, peak_night=peak)
        for shower, peak in peaks
        if (peak - night).days > shower.days_before_peak
    )
    return events
