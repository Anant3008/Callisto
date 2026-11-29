from math import radians, sin
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from callisto.conditions.weather import combined_weather_factor, transparency_factor

_MAX_LUNAR_PENALTY = 0.25
_NATURAL_SKYGLOW_MCD_M2 = 0.174
_MAX_SKYGLOW_PENALTY = 0.20


class Observability(BaseModel):
    version: Literal["preliminary-v5"] = "preliminary-v5"
    score: int | None = Field(ge=0, le=100)
    interval_cloud_factor: float | None
    elevation_factor: float
    moonlight_penalty: float
    moon_separation_deg: float
    transparency_factor: float | None
    skyglow_factor: float | None
    data_status: Literal["complete", "partial", "unavailable"]

    @computed_field
    @property
    def poor_viewing_reason(self) -> Literal["cloud", "haze", "score"] | None:
        if self.score is None:
            return None
        if self.interval_cloud_factor is not None and self.interval_cloud_factor <= 0.25:
            return "cloud"
        if self.transparency_factor is not None and self.transparency_factor <= 0.25:
            return "haze"
        return "score" if self.score == 0 else None


def lunar_glare(altitude_deg: float, illuminated_fraction: float, separation_deg: float) -> float:
    """Estimate moonlight impact on bright targets at the recommended look time."""
    if altitude_deg <= 0:
        return 0.0
    # Diffuse moonlight still contributes on the opposite side of the sky.
    proximity_factor = 1 - separation_deg / 360
    return _MAX_LUNAR_PENALTY * illuminated_fraction * sin(radians(altitude_deg)) * proximity_factor


def score_window(
    elevation_deg: float, cloud_factor: float | None, moonlight_penalty: float,
    moon_separation_deg: float, *, visibility_m: float | None = None,
    skyglow_mcd_m2: float | None = None,
) -> Observability:
    elevation_factor = sin(radians(elevation_deg))
    transparency = transparency_factor(visibility_m)
    skyglow = None if skyglow_mcd_m2 is None else (
        1 - _MAX_SKYGLOW_PENALTY * (skyglow_mcd_m2 / (skyglow_mcd_m2 + _NATURAL_SKYGLOW_MCD_M2))
    )
    score = None
    status = "unavailable"
    if cloud_factor is not None:
        weather = combined_weather_factor(cloud_factor, transparency)
        contrast = 1.0 if skyglow is None else skyglow
        score = round(100 * elevation_factor * weather * (1 - moonlight_penalty) * contrast)
        status = "partial" if transparency is None or skyglow is None else "complete"
    return Observability(
        score=score, interval_cloud_factor=cloud_factor, elevation_factor=elevation_factor, moonlight_penalty=moonlight_penalty,
        moon_separation_deg=moon_separation_deg, transparency_factor=transparency,
        skyglow_factor=skyglow, data_status=status,
    )
