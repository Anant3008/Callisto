from math import acos, cos, degrees, isfinite, log10, pi, radians, sin
from typing import Literal

from pydantic import BaseModel

# Falchi et al. (2016), standard clear US62 atmosphere at sea level.
REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS = 0.33
_NATURAL_ZENITH_REFERENCE_MCD_M2 = 0.174
_NANOLAMBERT_TO_MCD_M2 = 0.01 / pi
_MIN_MOON_SEPARATION_DEG = 10.0
_ISS_REFERENCE_RANGE_KM = 1000.0
_ISS_REFERENCE_V_MAG = -1.8  # Heavens-Above, at 1000 km and 90° phase


class ISSBrightness(BaseModel):
    model: Literal["iss-lambert-reference-v1"] = "iss-lambert-reference-v1"
    slant_range_km: float
    solar_phase_deg: float
    nominal_v_mag_above_atmosphere: float


class Photometry(BaseModel):
    model: Literal["clear-sky-reference-v1"] = "clear-sky-reference-v1"
    optical_airmass: float
    reference_v_extinction_mag_per_airmass: float
    clear_sky_extinction_v_mag: float
    clear_sky_transmission_fraction: float
    target_v_mag_above_atmosphere: float | None
    target_v_mag_clear_sky: float | None
    moonlight_v_mcd_m2: float | None
    artificial_zenith_mcd_m2: float | None
    reference_moonless_zenith_mcd_m2: float | None


def estimate_iss_brightness(slant_range_km: float, solar_phase_deg: float) -> ISSBrightness | None:
    """Estimate directly sunlit brightness with a catalog-anchored diffuse sphere."""
    if not isfinite(slant_range_km) or slant_range_km <= 0 or not 0 <= solar_phase_deg < 180:
        return None
    # Dividing the Lambert phase function by its value at quadrature cancels π.
    delta = radians(180 - solar_phase_deg)
    if delta < 0.01:
        relative_flux = delta ** 3 * (1 / 3 - delta ** 2 / 30 + delta ** 4 / 840)
    else:
        relative_flux = sin(delta) - delta * cos(delta)
    magnitude = (
        _ISS_REFERENCE_V_MAG
        + 5 * log10(slant_range_km / _ISS_REFERENCE_RANGE_KM)
        - 2.5 * log10(relative_flux)
    )
    return ISSBrightness(
        slant_range_km=slant_range_km, solar_phase_deg=solar_phase_deg,
        nominal_v_mag_above_atmosphere=magnitude,
    )


def optical_airmass(elevation_deg: float) -> float:
    """Kasten and Young (1989) relative optical air mass, for altitude 0–90°."""
    if not 0 <= elevation_deg <= 90:
        raise ValueError("Air mass requires an elevation from 0 to 90 degrees")
    return 1 / (sin(radians(elevation_deg)) + 0.50572 * (elevation_deg + 6.07995) ** -1.6364)


def venus_visual_magnitude(solar_distance_au: float, observer_distance_au: float, phase_deg: float) -> float | None:
    """Mallama and Hilton (2018), equations 3 and 4, above the atmosphere."""
    if not 0 < phase_deg < 179:
        return None
    distance_term = 5 * log10(solar_distance_au * observer_distance_au)
    if phase_deg <= 163.7:
        return distance_term - 4.384 + phase_deg * (
            -1.044e-3 + phase_deg * (3.687e-4 + phase_deg * (-2.814e-6 + phase_deg * 8.938e-9))
        )
    return distance_term + 236.05828 + phase_deg * (-2.81914 + phase_deg * 8.39034e-3)


def _scattering_airmass(elevation_deg: float) -> float:
    # Krisciunas and Schaefer use a different air mass for scattered light.
    return (1 - 0.96 * cos(radians(elevation_deg)) ** 2) ** -0.5


def reference_natural_sky_mcd_m2(
    elevation_deg: float, extinction_mag_per_airmass: float,
) -> float:
    """Krisciunas and Schaefer Eq. 2, normalized to the Falchi zenith reference."""
    airmass = _scattering_airmass(elevation_deg)
    return _NATURAL_ZENITH_REFERENCE_MCD_M2 * airmass * (
        10 ** (-0.4 * extinction_mag_per_airmass * (airmass - 1))
    )


def scattered_moonlight_nanolamberts(
    target_elevation_deg: float,
    moon_elevation_deg: float,
    moon_illumination: float,
    separation_deg: float,
    extinction_mag_per_airmass: float,
) -> float | None:
    """Krisciunas and Schaefer (1991), equations 3, 15, 20 and 21."""
    if moon_elevation_deg <= 0:
        return 0.0
    # Equation 21 is the wide-angle fit. Leave the lunar aureole unmodeled.
    if separation_deg <= _MIN_MOON_SEPARATION_DEG:
        return None
    phase_angle = degrees(acos(2 * moon_illumination - 1))
    lunar_illuminance = 10 ** (-0.4 * (3.84 + 0.026 * phase_angle + 4e-9 * phase_angle ** 4))
    scattering = (
        10 ** 5.36 * (1.06 + cos(radians(separation_deg)) ** 2)
        + 10 ** (6.15 - separation_deg / 40)
    )
    moon_transmission = 10 ** (-0.4 * extinction_mag_per_airmass * _scattering_airmass(moon_elevation_deg))
    target_transmission = 10 ** (-0.4 * extinction_mag_per_airmass * _scattering_airmass(target_elevation_deg))
    return scattering * lunar_illuminance * moon_transmission * (1 - target_transmission)


def estimate_photometry(
    target_elevation_deg: float,
    moon_elevation_deg: float,
    moon_illumination: float,
    moon_separation_deg: float,
    *,
    target_v_mag: float | None,
    artificial_zenith_mcd_m2: float | None,
) -> Photometry:
    airmass = optical_airmass(target_elevation_deg)
    extinction = REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS * airmass
    moonlight = scattered_moonlight_nanolamberts(
        target_elevation_deg, moon_elevation_deg, moon_illumination, moon_separation_deg,
        REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS,
    )
    return Photometry(
        optical_airmass=airmass,
        reference_v_extinction_mag_per_airmass=REFERENCE_V_EXTINCTION_MAG_PER_AIRMASS,
        clear_sky_extinction_v_mag=extinction,
        clear_sky_transmission_fraction=10 ** (-0.4 * extinction),
        target_v_mag_above_atmosphere=target_v_mag,
        target_v_mag_clear_sky=None if target_v_mag is None else target_v_mag + extinction,
        moonlight_v_mcd_m2=None if moonlight is None else moonlight * _NANOLAMBERT_TO_MCD_M2,
        artificial_zenith_mcd_m2=artificial_zenith_mcd_m2,
        reference_moonless_zenith_mcd_m2=(
            None if artificial_zenith_mcd_m2 is None else _NATURAL_ZENITH_REFERENCE_MCD_M2 + artificial_zenith_mcd_m2
        ),
    )
