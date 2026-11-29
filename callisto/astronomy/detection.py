from math import isfinite, log10, sqrt
from typing import Literal

from pydantic import BaseModel

from callisto.astronomy.photometry import (
    REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS,
    Photometry,
    reference_natural_sky_mcd_m2,
)

_ASTRONOMICAL_NIGHT_SOLAR_ELEVATION_DEG = -18.0
_SCOTOPIC_MIN_SKY_MCD_M2 = 0.01
_SCOTOPIC_MAX_SKY_MCD_M2 = 5.0
_ZERO_MAGNITUDE_LUX = 2.54e-6
_REFERENCE_ZENITH_FIELD_FACTOR = 2.0
_REFERENCE_OBSERVER_FACTOR = _REFERENCE_ZENITH_FIELD_FACTOR * 10 ** (
    -0.4 * REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS
)


class DetectionEstimate(BaseModel):
    model: Literal["crumey-dark-sky-reference-v1"] = "crumey-dark-sky-reference-v1"
    status: Literal[
        "reference", "twilight", "moonlight_unmodeled", "outside_scotopic_range",
        "target_magnitude_unavailable",
    ]
    solar_elevation_deg: float
    reference_zenith_field_factor: float = _REFERENCE_ZENITH_FIELD_FACTOR
    sky_background_mcd_m2: float | None = None
    limiting_v_mag_at_eye: float | None = None
    margin_v_mag: float | None = None


def limiting_v_magnitude_at_eye(sky_background_mcd_m2: float) -> float | None:
    """Crumey (2014), Eq. 53, expressed as the limiting magnitude at the eye."""
    if not _SCOTOPIC_MIN_SKY_MCD_M2 <= sky_background_mcd_m2 < _SCOTOPIC_MAX_SKY_MCD_M2:
        return None
    background_cd_m2 = sky_background_mcd_m2 / 1000
    # Crumey's illustrative F=2 includes extinction. Normalize it at the
    # reference zenith so it can be paired with an already attenuated target.
    threshold_lux = _REFERENCE_OBSERVER_FACTOR * (
        6.505e-4 * background_cd_m2 ** 0.25 - 8.461e-4 * background_cd_m2 ** 0.5
    ) ** 2
    return -2.5 * log10(threshold_lux / _ZERO_MAGNITUDE_LUX)


def twilight_limiting_v_magnitude_at_eye(sky_background_mcd_m2: float) -> float:
    """Crumey (2014), Eq. 25 with Eq. 28, using the Blackwell data fit."""
    background = sky_background_mcd_m2 / 1000
    quarter_power = background ** 0.25
    half_power = quarter_power ** 2
    root = sqrt(half_power * (5.949e-8 + quarter_power * (-2.389e-7 + 2.459e-7 * quarter_power)))
    threshold_lux = _REFERENCE_OBSERVER_FACTOR * (root + 4.120e-4 * quarter_power - 4.225e-4 * half_power) ** 2
    return -2.5 * log10(threshold_lux / _ZERO_MAGNITUDE_LUX)


def estimate_dark_sky_detection(
    photometry: Photometry, target_elevation_deg: float, solar_elevation_deg: float,
) -> DetectionEstimate:
    """Reference margin for a point source against natural sky plus moonlight."""
    target_mag = photometry.target_v_mag_clear_sky
    if target_mag is None or not isfinite(target_mag):
        return DetectionEstimate(status="target_magnitude_unavailable", solar_elevation_deg=solar_elevation_deg)
    if solar_elevation_deg > _ASTRONOMICAL_NIGHT_SOLAR_ELEVATION_DEG:
        return DetectionEstimate(status="twilight", solar_elevation_deg=solar_elevation_deg)
    if photometry.moonlight_v_mcd_m2 is None:
        return DetectionEstimate(status="moonlight_unmodeled", solar_elevation_deg=solar_elevation_deg)
    # The atlas supplies zenith skyglow. It cannot fill in the artificial
    # luminance in the target's direction, so this is a dark-site reference.
    background = reference_natural_sky_mcd_m2(
        target_elevation_deg, photometry.reference_v_extinction_mag_per_airmass,
    ) + photometry.moonlight_v_mcd_m2
    limit = limiting_v_magnitude_at_eye(background)
    if limit is None:
        return DetectionEstimate(
            status="outside_scotopic_range", solar_elevation_deg=solar_elevation_deg,
            sky_background_mcd_m2=background,
        )
    return DetectionEstimate(
        status="reference", solar_elevation_deg=solar_elevation_deg, sky_background_mcd_m2=background,
        limiting_v_mag_at_eye=limit, margin_v_mag=limit - target_mag,
    )
