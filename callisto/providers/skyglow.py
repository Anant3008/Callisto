from math import isfinite
from os import environ
from pathlib import Path

from callisto.astronomy.orbit import Observer

try:
    import rasterio
    from rasterio.errors import RasterioError
    from rasterio.windows import Window
except ImportError:
    rasterio = None


def artificial_skyglow(observer: Observer) -> float | None:
    """Sample artificial zenith luminance in mcd/m² from a local WGS84 atlas."""
    path = environ.get("CALLISTO_SKYGLOW_RASTER")
    if not path or rasterio is None:
        return None
    try:
        with rasterio.open(Path(path).expanduser(), driver="GTiff") as atlas:
            if atlas.crs is None or atlas.crs.to_epsg() != 4326:
                return None
            longitude = -180 if observer.longitude_deg == 180 else observer.longitude_deg
            row, column = atlas.index(longitude, observer.latitude_deg)
            if not (0 <= row < atlas.height and 0 <= column < atlas.width):
                return None
            sample = atlas.read(1, window=Window(column, row, 1, 1), masked=True)
            if sample.mask.any():
                return None
            value = float(sample[0, 0]) * atlas.scales[0] + atlas.offsets[0]
            return value if isfinite(value) and value >= 0 else None
    except (OSError, RasterioError, ValueError):
        return None
