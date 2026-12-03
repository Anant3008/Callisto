from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby

from pydantic import BaseModel
from skyfield.api import Star, load, wgs84
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.orbit import Observer

_TIMESCALE = load.timescale(builtin=True)
_STEP = timedelta(minutes=15)
_PREVIEW = timedelta(days=45)
_SOURCE = "https://www.imo.net/calendar/"


@dataclass(frozen=True)
class Shower:
    name: str
    first_night: date
    peak_night: date
    last_night: date
    ra_deg: float
    dec_deg: float


# Dates follow the IMO 2026/2027 web calendar. Radiants use its working list.
# shortcut: fixed peak radiants and a dated catalog, add radiant drift and refresh the catalog for later seasons.
_SHOWERS = (
    Shower("Geminids", date(2026, 12, 4), date(2026, 12, 13), date(2026, 12, 17), 112, 33),
    Shower("Ursids", date(2026, 12, 17), date(2026, 12, 21), date(2026, 12, 26), 217, 76),
    Shower("Quadrantids", date(2026, 12, 28), date(2027, 1, 3), date(2027, 1, 12), 230, 49),
    Shower("Lyrids", date(2027, 4, 14), date(2027, 4, 21), date(2027, 4, 30), 271, 34),
    Shower("Eta Aquariids", date(2027, 4, 19), date(2027, 5, 5), date(2027, 5, 28), 338, -1),
    Shower("Perseids", date(2027, 7, 17), date(2027, 8, 12), date(2027, 8, 24), 48, 58),
)


class MeteorShowerEvent(BaseModel):
    name: str
    peak_night: date
    source_url: str = _SOURCE
    window_start: datetime | None = None
    window_end: datetime | None = None
    cloud_factor: float | None = None


def worldwide_showers(day: date) -> list[MeteorShowerEvent]:
    return [
        MeteorShowerEvent(name=shower.name, peak_night=shower.peak_night)
        for shower in _SHOWERS
        if shower.last_night >= day and shower.peak_night <= day + _PREVIEW
    ]


def meteor_showers(
    night: date, start: datetime, end: datetime, observer: Observer, ephemeris: SpiceKernel,
) -> list[MeteorShowerEvent]:
    """List near-term calendar peaks and active showers with a local dark-sky window."""
    events = []
    active = [shower for shower in _SHOWERS if shower.first_night <= night <= shower.last_night]
    if active and start + _STEP <= end:
        samples = [start + index * _STEP for index in range((end - start) // _STEP + 1)]
        location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
        origin = (ephemeris["earth"] + location).at(_TIMESCALE.from_datetimes(samples))
        dark = origin.observe(ephemeris["sun"]).apparent().altaz()[0].degrees <= -18
        for shower in active:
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
                    name=shower.name, peak_night=shower.peak_night,
                    window_start=samples[longest[0]], window_end=samples[longest[-1]],
                ))
    events.extend(
        MeteorShowerEvent(name=shower.name, peak_night=shower.peak_night)
        for shower in _SHOWERS
        if night < shower.first_night and shower.peak_night <= night + _PREVIEW
    )
    return events
