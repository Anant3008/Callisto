import json
import unittest
from datetime import datetime, timedelta, timezone
from math import atan2, cos, degrees, radians, sin, sqrt
from pathlib import Path

from callisto.astronomy.orbit import Observer, satellite_position

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "iss_bluffton.json"


class SatellitePositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.observer = Observer(**cls.fixture["observer"])

    def position_at(self, timestamp):
        return satellite_position(*self.fixture["tle"], self.observer, timestamp)

    def test_matches_reference_positions(self):
        tolerance = self.fixture["angular_tolerance_deg"]
        for sample in self.fixture["samples"]:
            with self.subTest(timestamp=sample["utc"]):
                position = self.position_at(datetime.fromisoformat(sample["utc"]))
                azimuth_delta = (position.azimuth_deg - sample["azimuth_deg"] + 180) % 360 - 180
                actual_elevation = radians(position.elevation_deg)
                expected_elevation = radians(sample["elevation_deg"])
                # Compare directions on the sky. Azimuth is sensitive near the zenith.
                half_chord_squared = (
                    sin((actual_elevation - expected_elevation) / 2) ** 2
                    + cos(actual_elevation) * cos(expected_elevation)
                    * sin(radians(azimuth_delta) / 2) ** 2
                )
                separation = degrees(
                    2 * atan2(sqrt(half_chord_squared), sqrt(1 - half_chord_squared))
                )
                self.assertLessEqual(separation, tolerance)
                self.assertGreaterEqual(position.azimuth_deg, 0)
                self.assertLess(position.azimuth_deg, 360)

    def test_equivalent_offset_timestamp_produces_the_same_position(self):
        instant = datetime.fromisoformat(self.fixture["samples"][0]["utc"])
        offset = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(self.position_at(instant), self.position_at(instant.astimezone(offset)))

    def test_rejects_a_timestamp_without_timezone(self):
        instant = datetime.fromisoformat(self.fixture["samples"][0]["utc"])
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.position_at(instant.replace(tzinfo=None))

    def test_rejects_out_of_range_and_nonfinite_observer_values(self):
        cases = [
            (91, 0, 0), (-91, 0, 0), (0, 181, 0), (0, -181, 0),
            (float("nan"), 0, 0), (0, float("inf"), 0), (0, 0, float("-inf")),
        ]
        for coordinates in cases:
            with self.subTest(coordinates=coordinates):
                with self.assertRaises(ValueError):
                    Observer(*coordinates)

    def test_accepts_coordinate_boundaries_and_negative_elevation(self):
        instant = datetime.fromisoformat(self.fixture["samples"][0]["utc"])
        for observer in (Observer(90, 180, 0), Observer(-90, -180, -10)):
            with self.subTest(observer=observer):
                position = satellite_position(*self.fixture["tle"], observer, instant)
                self.assertGreaterEqual(position.elevation_deg, -90)
                self.assertLessEqual(position.elevation_deg, 90)
