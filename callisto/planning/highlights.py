"""Sample local planetary pairings and score the best viewing opportunity."""

from datetime import date, datetime, timedelta, timezone
from math import radians, sin
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.orbit import (
    Observer, Planet, SatellitePosition, VisibilityWindow, moon_conditions, planet_observation,
)
from callisto.conditions.weather import CloudHour, cloud_factor, surface_visibility, transparency_factor

Companion = Literal["Moon"] | Planet
_MAX_SEPARATION = 6.0
_MIN_ALTITUDE = 10.0
_STEP = timedelta(minutes=10)
_STEP_SECONDS = int(_STEP.total_seconds())
_SAMPLE_DURATION = timedelta(minutes=2)


class HighlightSource(BaseModel):
    url: HttpUrl
    title: str


class PlanetStory(BaseModel):
    planet: Planet
    place: str = Field(min_length=1, max_length=100)
    occurred_on: date
    headline: str = Field(min_length=1, max_length=120)
    fact: str = Field(min_length=1, max_length=450)
    line: str = Field(min_length=1, max_length=180)
    source: HighlightSource


class PlanetHighlight(BaseModel):
    planet: Planet
    companion: Companion
    look_time: datetime
    azimuth_deg: float
    elevation_deg: float
    separation_deg: float
    score: int | None = Field(ge=0, le=10)
    line: str = ""
    observing_tip: str = ""
    sources: list[HighlightSource] = Field(default_factory=list)


def viewing_score(separation: float, altitude: float, clouds: float | None,
                  visibility: float | None, skyglow: float | None) -> int | None:
    """Rate geometric closeness and cap it using local conditions."""
    transparency = transparency_factor(visibility)
    if clouds is None or transparency is None:
        return None
    if clouds <= 0.25 or transparency <= 0.25:
        return 0
    interest = round(3 + 7 * (1 - separation / _MAX_SEPARATION))
    conditions = min(clouds, transparency, sin(radians(altitude)) / sin(radians(35)), 1)
    return min(interest, round(10 * conditions), 10 if skyglow is not None else 8)


def find_highlights(
    windows: list[tuple[Planet, VisibilityWindow]], observer: Observer, ephemeris: SpiceKernel,
    forecast: list[CloudHour] | None, skyglow: float | None,
) -> list[PlanetHighlight]:
    results: dict[tuple[str, str], PlanetHighlight] = {}
    positions: dict[tuple[str, datetime], SatellitePosition] = {}
    hours = forecast or []

    def direction(body: Companion, instant: datetime) -> SatellitePosition:
        key = (body, instant)
        if key not in positions:
            positions[key] = (moon_conditions(observer, instant, ephemeris)[0] if body == "Moon"
                              else planet_observation(body, observer, instant, ephemeris)[0])
        return positions[key]

    for index, (planet, window) in enumerate(windows):
        overlaps = [("Moon", window.start, window.end)]
        overlaps.extend((other, max(window.start, companion.start), min(window.end, companion.end))
                        for other, companion in windows[index + 1:] if other != planet)
        for companion, start, end in overlaps:
            if end - start < _SAMPLE_DURATION:
                continue
            first = start + _SAMPLE_DURATION / 2
            last = end - _SAMPLE_DURATION / 2
            samples = {first, last, first + (last - first) / 2}
            instant = datetime.fromtimestamp(
                ((int(first.timestamp()) + _STEP_SECONDS - 1) // _STEP_SECONDS) * _STEP_SECONDS,
                timezone.utc,
            )
            while instant <= last:
                if instant >= first:
                    samples.add(instant)
                instant += _STEP
            for instant in sorted(samples):
                primary, secondary = direction(planet, instant), direction(companion, instant)
                altitude = min(primary.elevation_deg, secondary.elevation_deg)
                separation = primary.separation_deg(secondary)
                if altitude < _MIN_ALTITUDE or separation > _MAX_SEPARATION:
                    continue
                left, right = instant - _SAMPLE_DURATION / 2, instant + _SAMPLE_DURATION / 2
                score = viewing_score(separation, altitude, cloud_factor(left, right, hours),
                                      surface_visibility(left, right, hours), skyglow)
                pair = tuple(sorted((planet, companion)))
                candidate = PlanetHighlight(planet=planet, companion=companion, look_time=instant,
                                            azimuth_deg=primary.azimuth_deg, elevation_deg=primary.elevation_deg,
                                            separation_deg=separation, score=score)
                previous = results.get(pair)
                if previous is None or _rank(candidate) < _rank(previous):
                    results[pair] = candidate
    return sorted(results.values(), key=_rank)


def _rank(highlight: PlanetHighlight) -> tuple[int, float, datetime]:
    return (-(highlight.score if highlight.score is not None else -1),
            highlight.separation_deg, highlight.look_time)
