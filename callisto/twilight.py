from bisect import bisect_right
from itertools import product
from math import log10
from typing import Literal

from pydantic import BaseModel

_BEARINGS_DEG = (0.0, 22.5, 45.0, 90.0, 135.0, 180.0)
_SUN_ALTITUDES_DEG = (-15.0, -12.0, -9.0, -6.0)
_VIEW_ALTITUDES_DEG = (0.0, 10.0, 30.0, 50.0, 70.0, 90.0)
_CD_PER_FT2_TO_MCD_PER_M2 = 1000 / 0.3048 ** 2

# Koomen et al. (1952), Table II. Clear twilight in rural Maryland at 30 m.
# Each block is a bearing from the Sun. Rows run from Sun altitude -15° to
# -6°, and columns from view altitude 0° to 90°. Values are cd/ft².
_MARYLAND_SKY_CD_FT2 = (
    (
        (0.00028, 0.00021, 0.00011, 0.000062, 0.000057, 0.00004),
        (0.0017, 0.0015, 0.0006, 0.00023, 0.00016, 0.00012),
        (0.035, 0.03, 0.0072, 0.004, 0.0019, 0.0015),
        (0.8, 0.7, 0.3, 0.12, 0.08, 0.06),
    ),
    (
        (0.00019, 0.00017, 0.00011, 0.000062, 0.000055, 0.00004),
        (0.0012, 0.0011, 0.0005, 0.00022, 0.00015, 0.00012),
        (0.029, 0.025, 0.007, 0.0033, 0.0018, 0.0015),
        (0.6, 0.65, 0.3, 0.1, 0.075, 0.06),
    ),
    (
        (0.00012, 0.00012, 0.000098, 0.00006, 0.00005, 0.00004),
        (0.0008, 0.00068, 0.00037, 0.00019, 0.00014, 0.00012),
        (0.018, 0.015, 0.005, 0.0028, 0.0016, 0.0015),
        (0.42, 0.35, 0.20, 0.08, 0.062, 0.06),
    ),
    (
        (0.00007, 0.00007, 0.000075, 0.000052, 0.000046, 0.00004),
        (0.00035, 0.00035, 0.00025, 0.00016, 0.00012, 0.00012),
        (0.0054, 0.0045, 0.0034, 0.002, 0.0014, 0.0015),
        (0.15, 0.09, 0.09, 0.07, 0.05, 0.06),
    ),
    (
        (0.000056, 0.000055, 0.00005, 0.000045, 0.000043, 0.00004),
        (0.00025, 0.00025, 0.0002, 0.00015, 0.00010, 0.00012),
        (0.0032, 0.003, 0.0025, 0.002, 0.0013, 0.0015),
        (0.09, 0.07, 0.07, 0.07, 0.05, 0.06),
    ),
    (
        (0.000056, 0.000054, 0.00005, 0.000046, 0.00004, 0.00004),
        (0.00025, 0.00025, 0.0002, 0.00017, 0.00011, 0.00012),
        (0.0032, 0.003, 0.0025, 0.002, 0.0015, 0.0015),
        (0.09, 0.08, 0.07, 0.07, 0.05, 0.06),
    ),
)


class TwilightReference(BaseModel):
    model: Literal["koomen-maryland-twilight-v1"] = "koomen-maryland-twilight-v1"
    solar_elevation_deg: float
    bearing_from_sun_deg: float
    reference_sky_mcd_m2: float


def _bracket(axis: tuple[float, ...], value: float) -> tuple[tuple[int, float], tuple[int, float]]:
    right = min(bisect_right(axis, value), len(axis) - 1)
    left = right - 1
    fraction = (value - axis[left]) / (axis[right] - axis[left])
    return (left, 1 - fraction), (right, fraction)


def estimate_twilight_reference(
    solar_elevation_deg: float, solar_azimuth_deg: float,
    target_elevation_deg: float, target_azimuth_deg: float,
) -> TwilightReference | None:
    """Interpolate the measured clear sky reference in log luminance."""
    if not _SUN_ALTITUDES_DEG[0] <= solar_elevation_deg <= _SUN_ALTITUDES_DEG[-1]:
        return None
    if not _VIEW_ALTITUDES_DEG[0] <= target_elevation_deg <= _VIEW_ALTITUDES_DEG[-1]:
        return None
    if not 0 <= solar_azimuth_deg <= 360 or not 0 <= target_azimuth_deg <= 360:
        return None
    bearing = abs((target_azimuth_deg - solar_azimuth_deg + 180) % 360 - 180)
    corners = product(
        _bracket(_BEARINGS_DEG, bearing),
        _bracket(_SUN_ALTITUDES_DEG, solar_elevation_deg),
        _bracket(_VIEW_ALTITUDES_DEG, target_elevation_deg),
    )
    log_luminance = sum(
        bearing_weight * sun_weight * view_weight * log10(_MARYLAND_SKY_CD_FT2[z][h][p])
        for (z, bearing_weight), (h, sun_weight), (p, view_weight) in corners
    )
    return TwilightReference(
        solar_elevation_deg=solar_elevation_deg,
        bearing_from_sun_deg=bearing,
        reference_sky_mcd_m2=10 ** log_luminance * _CD_PER_FT2_TO_MCD_PER_M2,
    )
