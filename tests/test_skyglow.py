import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
try:
    import rasterio
    from rasterio.transform import from_origin
except ImportError:
    rasterio = None

from callisto.astronomy.orbit import Observer
from callisto.providers.skyglow import artificial_skyglow

PIXEL_SIZE = 1
NODATA = -9999
CITY_SKYGLOW = 2.5
RAW_SKYGLOW = 200
BAND_SCALE = 0.01
BAND_OFFSET = 0.5


@unittest.skipIf(rasterio is None, "Install the skyglow extra to test GeoTIFF lookup")
class SkyglowTests(unittest.TestCase):
    def test_samples_the_correct_pixel_and_preserves_unknowns(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "atlas.tif"
            with rasterio.open(path, "w", driver="GTiff", width=2, height=1, count=1,
                               dtype="float32", crs="EPSG:4326", nodata=NODATA,
                               transform=from_origin(0, 1, PIXEL_SIZE, PIXEL_SIZE)) as raster:
                raster.write(np.array([[CITY_SKYGLOW, NODATA]], dtype="float32"), 1)
            with patch.dict("os.environ", {"CALLISTO_SKYGLOW_RASTER": str(path)}):
                self.assertEqual(artificial_skyglow(Observer(0.5, 0.5)), CITY_SKYGLOW)
                self.assertIsNone(artificial_skyglow(Observer(0.5, 1.5)))
                self.assertIsNone(artificial_skyglow(Observer(0.5, 2.5)))

    def test_decodes_a_scaled_and_offset_atlas_band(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "packed.tif"
            with rasterio.open(path, "w", driver="GTiff", width=2, height=1, count=1,
                               dtype="int16", crs="EPSG:4326", nodata=NODATA,
                               transform=from_origin(0, 1, PIXEL_SIZE, PIXEL_SIZE)) as raster:
                raster.write(np.array([[RAW_SKYGLOW, NODATA]], dtype="int16"), 1)
                raster.scales = (BAND_SCALE,)
                raster.offsets = (BAND_OFFSET,)
            with patch.dict("os.environ", {"CALLISTO_SKYGLOW_RASTER": str(path)}):
                self.assertEqual(artificial_skyglow(Observer(0.5, 0.5)), CITY_SKYGLOW)
                self.assertIsNone(artificial_skyglow(Observer(0.5, 1.5)))
