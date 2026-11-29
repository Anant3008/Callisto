from collections.abc import Callable
from datetime import datetime, timedelta
from math import ceil
from typing import Literal

from pydantic import BaseModel
from skyfield.jpllib import SpiceKernel

from callisto.astronomy.detection import twilight_limiting_v_magnitude_at_eye
from callisto.astronomy.orbit import Observer, solar_direction, venus_observation
from callisto.astronomy.photometry import REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS, optical_airmass
from callisto.astronomy.twilight import estimate_twilight_reference

_SAMPLE_STEP = timedelta(minutes=5)
_MAX_GRID_STEPS = 24


class VenusTimingComparison(BaseModel):
    model: Literal["koomen-crumey-venus-timing-v1"] = "koomen-crumey-venus-timing-v1"
    baseline_time: datetime
    baseline_margin_v_mag: float
    candidate_time: datetime
    candidate_margin_v_mag: float
    applied: bool = False


def compare_venus_twilight_times(
    observer: Observer,
    ephemeris: SpiceKernel,
    baseline: datetime,
    first: datetime,
    last: datetime,
    has_equivalent_weather: Callable[[datetime], bool],
) -> VenusTimingComparison | None:
    """Compare a bounded grid of look times using the same twilight reference."""
    if first >= last:
        return None
    baseline_margin = _twilight_margin(observer, baseline, ephemeris)
    if baseline_margin is None:
        return None
    steps = min(_MAX_GRID_STEPS, ceil((last - first) / _SAMPLE_STEP))
    best_time, best_margin = baseline, baseline_margin
    for index in range(steps + 1):
        instant = first + (last - first) * (index / steps)
        if instant == baseline or not has_equivalent_weather(instant):
            continue
        margin = _twilight_margin(observer, instant, ephemeris)
        if margin is not None and margin > best_margin:
            best_time, best_margin = instant, margin
    if best_time == baseline:
        return None
    return VenusTimingComparison(
        baseline_time=baseline, baseline_margin_v_mag=baseline_margin,
        candidate_time=best_time, candidate_margin_v_mag=best_margin,
    )


def _twilight_margin(observer: Observer, instant: datetime, ephemeris: SpiceKernel) -> float | None:
    sun = solar_direction(observer, instant, ephemeris)
    position, magnitude = venus_observation(observer, instant, ephemeris)
    sky = estimate_twilight_reference(
        sun.elevation_deg, sun.azimuth_deg, position.elevation_deg, position.azimuth_deg,
    )
    if magnitude is None or sky is None:
        return None
    extinction = REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS * optical_airmass(position.elevation_deg)
    limit = twilight_limiting_v_magnitude_at_eye(sky.reference_sky_mcd_m2)
    return limit - (magnitude + extinction)
