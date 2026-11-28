from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import asin, cos, degrees, isfinite, radians, sin, sqrt

from skyfield.api import EarthSatellite, load, wgs84
from skyfield.constants import DAY_S
from skyfield.jpllib import SpiceKernel
from skyfield.positionlib import ICRF
from skyfield.searchlib import find_discrete, find_maxima, find_minima

_TIMESCALE = load.timescale(builtin=True)
_EDGE_INSET = timedelta(seconds=0.5)
_ENVIRONMENT_STEP_DAYS = 5 / DAY_S
_PLANET_EXTREMA_STEP_DAYS = 15 * 60 / DAY_S


@dataclass(frozen=True)
class Observer:
    """WGS84 coordinates with elevation in meters above the ellipsoid."""

    latitude_deg: float
    longitude_deg: float
    elevation_m: float = 0.0

    def __post_init__(self) -> None:
        if not -90 <= self.latitude_deg <= 90:
            raise ValueError("Latitude must be between -90 and 90 degrees")
        if not -180 <= self.longitude_deg <= 180:
            raise ValueError("Longitude must be between -180 and 180 degrees")
        if not isfinite(self.elevation_m):
            raise ValueError("Elevation must be finite")


@dataclass(frozen=True)
class SatellitePosition:
    azimuth_deg: float
    elevation_deg: float

    def separation_deg(self, other: "SatellitePosition") -> float:
        """Return the great-circle angle between two directions at the same site."""
        elevation = radians(self.elevation_deg)
        other_elevation = radians(other.elevation_deg)
        azimuth_delta = radians(other.azimuth_deg - self.azimuth_deg)
        haversine = (
            sin((other_elevation - elevation) / 2) ** 2
            + cos(elevation) * cos(other_elevation) * sin(azimuth_delta / 2) ** 2
        )
        return degrees(2 * asin(sqrt(min(1.0, max(0.0, haversine)))))


@dataclass(frozen=True)
class VisibilityWindow:
    start: datetime
    end: datetime
    look_time: datetime
    position: SatellitePosition


def _checked_position(position: ICRF) -> ICRF:
    message = position.message
    error = next((item for item in message if item), None) if isinstance(message, list) else message
    if error:
        raise ValueError(f"Satellite propagation failed: {error}")
    return position


def _direction(topocentric: ICRF) -> SatellitePosition:
    elevation, azimuth, _ = topocentric.altaz()
    return SatellitePosition(float(azimuth.degrees) % 360, float(elevation.degrees))


def _visibility_bounds(
    start: datetime, end: datetime, min_elevation_deg: float, max_solar_elevation_deg: float
) -> tuple[datetime, datetime]:
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("The interval bounds must be timezone-aware")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("The interval end must follow its start")
    if not 0 <= min_elevation_deg <= 90:
        raise ValueError("Minimum elevation must be between 0 and 90 degrees")
    if not -90 <= max_solar_elevation_deg <= 90:
        raise ValueError("Maximum solar elevation must be between -90 and 90 degrees")
    return start, end


def satellite_position(
    tle_line1: str, tle_line2: str, observer: Observer, instant: datetime
) -> SatellitePosition:
    """Calculate geometric elevation and azimuth east of true north from a TLE."""
    satellite = EarthSatellite(tle_line1, tle_line2, ts=_TIMESCALE)
    return satellite_direction(satellite, observer, instant)


def satellite_direction(
    satellite: EarthSatellite, observer: Observer, instant: datetime
) -> SatellitePosition:
    if instant.utcoffset() is None:
        raise ValueError("The observation time must be timezone-aware")

    location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    return _direction(_checked_position((satellite - location).at(_TIMESCALE.from_datetime(instant))))


def venus_position(
    observer: Observer, instant: datetime, ephemeris: SpiceKernel
) -> SatellitePosition:
    if instant.utcoffset() is None:
        raise ValueError("The observation time must be timezone-aware")
    location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    origin = ephemeris["earth"] + location
    apparent = origin.at(_TIMESCALE.from_datetime(instant)).observe(ephemeris["venus"]).apparent()
    return _direction(apparent)


def moon_conditions(
    observer: Observer, instant: datetime, ephemeris: SpiceKernel
) -> tuple[SatellitePosition, float]:
    """Return the local lunar direction and illuminated fraction at look time."""
    at = _TIMESCALE.from_datetime(instant)
    location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    origin = ephemeris["earth"] + location
    moon = origin.at(at).observe(ephemeris["moon"])
    return _direction(moon.apparent()), float(moon.fraction_illuminated(ephemeris["sun"]))


def satellite_visibility_windows(
    tle_line1: str,
    tle_line2: str,
    observer: Observer,
    start: datetime,
    end: datetime,
    ephemeris: SpiceKernel,
    *,
    min_elevation_deg: float = 10.0,
    max_solar_elevation_deg: float = -6.0,
) -> list[VisibilityWindow]:
    """Find geometric viewing windows from a TLE."""
    return satellite_windows(
        EarthSatellite(tle_line1, tle_line2, ts=_TIMESCALE),
        observer, start, end, ephemeris,
        min_elevation_deg=min_elevation_deg,
        max_solar_elevation_deg=max_solar_elevation_deg,
    )


def satellite_windows(
    satellite: EarthSatellite,
    observer: Observer,
    start: datetime,
    end: datetime,
    ephemeris: SpiceKernel,
    *,
    min_elevation_deg: float = 10.0,
    max_solar_elevation_deg: float = -6.0,
) -> list[VisibilityWindow]:
    """Find geometric viewing windows over a UTC-normalized observing interval.

    Pass crossings use Skyfield's subsecond event search. Shadow and twilight
    boundaries are refined from a five-second sampling grid inside each pass.
    """
    start, end = _visibility_bounds(start, end, min_elevation_deg, max_solar_elevation_deg)

    location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    topocentric = satellite - location
    solar_observer = ephemeris["earth"] + location
    sun = ephemeris["sun"]

    def sunlit(at):
        return _checked_position(satellite.at(at)).is_sunlit(ephemeris)

    def dark(at):
        solar_elevation = solar_observer.at(at).observe(sun).apparent().altaz()[0].degrees
        return solar_elevation <= max_solar_elevation_deg

    sunlit.step_days = dark.step_days = _ENVIRONMENT_STEP_DAYS
    start_at, end_at = (_TIMESCALE.from_datetime(bound) for bound in (start, end))
    _checked_position(satellite.at(start_at))
    _checked_position(satellite.at(end_at))
    # A very short datetime interval can collapse to one float Julian date.
    pass_edges = {start, end}
    peaks = []
    if start_at.tt < end_at.tt:
        times, events = satellite.find_events(location, start_at, end_at, min_elevation_deg)
        for time, event in zip(times.utc_datetime(), events):
            if event == 1:
                peaks.append(time)
            elif start < time < end:
                pass_edges.add(time)

    windows = []
    boundaries = sorted(pass_edges)
    for rise, setting in zip(boundaries, boundaries[1:]):
        middle = _TIMESCALE.from_datetime(rise + (setting - rise) / 2)
        if _direction(_checked_position(topocentric.at(middle))).elevation_deg < min_elevation_deg:
            continue

        first, last = (_TIMESCALE.from_datetime(bound) for bound in (rise, setting))
        edges = {rise, setting}
        if first.tt < last.tt:
            for condition in (sunlit, dark):
                transitions, _ = find_discrete(first, last, condition)
                edges.update(time for time in transitions.utc_datetime() if rise < time < setting)

        environment_edges = sorted(edges)
        for left, right in zip(environment_edges, environment_edges[1:]):
            middle_time = left + (right - left) / 2
            inset = min(_EDGE_INSET, (right - left) / 2)
            candidates = {middle_time, left + inset, right - inset}
            candidates.update(peak for peak in peaks if left < peak < right)
            eligible = []
            for candidate in sorted(candidates):
                if not left < candidate < right:
                    continue
                at = _TIMESCALE.from_datetime(candidate)
                position = _direction(_checked_position(topocentric.at(at)))
                if position.elevation_deg >= min_elevation_deg and sunlit(at) and dark(at):
                    eligible.append((candidate, position))
            if eligible:
                look_time, position = max(eligible, key=lambda item: item[1].elevation_deg)
                windows.append(VisibilityWindow(left, right, look_time, position))

    return windows


def _threshold_crossings(start, end, condition, extrema):
    # Split at extrema so a brief threshold crossing can be bracketed even
    # when it lies entirely between two samples of the extrema search.
    edges = [start, *sorted(extrema, key=lambda time: time.tt), end]
    condition.step_days = 1.0
    crossings = []
    for left, right in zip(edges, edges[1:]):
        if left.tt < right.tt and condition(left) != condition(right):
            times, _ = find_discrete(left, right, condition)
            crossings.extend(times.utc_datetime())
    return crossings


def venus_visibility_windows(
    observer: Observer,
    start: datetime,
    end: datetime,
    ephemeris: SpiceKernel,
    *,
    min_elevation_deg: float = 10.0,
    max_solar_elevation_deg: float = -6.0,
) -> list[VisibilityWindow]:
    """Find Venus viewing windows and their highest eligible look direction."""
    start, end = _visibility_bounds(start, end, min_elevation_deg, max_solar_elevation_deg)
    location = wgs84.latlon(observer.latitude_deg, observer.longitude_deg, observer.elevation_m)
    origin = ephemeris["earth"] + location
    venus, sun = ephemeris["venus"], ephemeris["sun"]

    def venus_direction(at):
        return origin.at(at).observe(venus).apparent()

    def venus_altitude(at):
        return venus_direction(at).altaz()[0].degrees

    def solar_altitude(at):
        return origin.at(at).observe(sun).apparent().altaz()[0].degrees

    def high_enough(at):
        return venus_altitude(at) >= min_elevation_deg

    def dark_enough(at):
        return solar_altitude(at) <= max_solar_elevation_deg

    first, last = (_TIMESCALE.from_datetime(bound) for bound in (start, end))
    edges = {start, end}
    peak_times = []
    if first.tt < last.tt:
        for altitude, condition in ((venus_altitude, high_enough), (solar_altitude, dark_enough)):
            altitude.step_days = _PLANET_EXTREMA_STEP_DAYS
            peaks, _ = find_maxima(first, last, altitude)
            troughs, _ = find_minima(first, last, altitude)
            edges.update(
                crossing for crossing in _threshold_crossings(first, last, condition, [*peaks, *troughs])
                if start < crossing < end
            )
            if altitude is venus_altitude:
                peak_times.extend(peaks.utc_datetime())

    windows = []
    boundaries = sorted(edges)
    for left, right in zip(boundaries, boundaries[1:]):
        midpoint = left + (right - left) / 2
        if not left < midpoint < right:
            continue
        at_midpoint = _TIMESCALE.from_datetime(midpoint)
        if not (high_enough(at_midpoint) and dark_enough(at_midpoint)):
            continue

        inset = min(_EDGE_INSET, (right - left) / 2)
        candidates = {midpoint, left + inset, right - inset}
        candidates.update(peak for peak in peak_times if left < peak < right)
        directions = []
        for instant in sorted(candidates):
            at = _TIMESCALE.from_datetime(instant)
            position = _direction(venus_direction(at))
            if position.elevation_deg >= min_elevation_deg and dark_enough(at):
                directions.append((instant, position))
        look_time, position = max(directions, key=lambda item: item[1].elevation_deg)
        windows.append(VisibilityWindow(left, right, look_time, position))
    return windows
