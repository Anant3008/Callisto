import json
import unittest
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path

from skyfield.api import load_file

from callisto.astronomy.orbit import Observer, satellite_position, satellite_visibility_windows

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "iss_bluffton.json"
# Historical pass over the South Pacific, using the same ISS elements as Bluffton.
OBSERVER = Observer(-30, -83.8917)
START = datetime.fromisoformat("2014-01-23T02:56:00Z")
END = datetime.fromisoformat("2014-01-23T03:01:00Z")
MIN_ELEVATION = 10.0
CIVIL_TWILIGHT = -6.0
DARKNESS_CROSSING = -25.8
# Reference crossings refined from one-second Skyfield samples with JPL DE421.
ELEVATION_ENTRY = datetime.fromisoformat("2014-01-23T02:56:22.205Z")
DARKNESS_ENTRY = datetime.fromisoformat("2014-01-23T02:57:16.844Z")
SHADOW_ENTRY = datetime.fromisoformat("2014-01-23T02:57:52.713Z")
BOUNDARY_TOLERANCE_SECONDS = 0.6
LOOK_TIME_TOLERANCE_SECONDS = 1.0
SHORT_INTERVAL = timedelta(microseconds=2)
OFFSET = timezone(timedelta(hours=5, minutes=30))


class SatelliteVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tle = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["tle"]
        cls.ephemeris = load_file(str(files("skyfield_data").joinpath("data/de421.bsp")))
        cls.addClassCleanup(cls.ephemeris.close)

    def windows(self, start=START, end=END, min_elevation=MIN_ELEVATION,
                max_solar_elevation=CIVIL_TWILIGHT, observer=OBSERVER):
        return satellite_visibility_windows(
            *self.tle, observer, start, end, self.ephemeris,
            min_elevation_deg=min_elevation,
            max_solar_elevation_deg=max_solar_elevation,
        )

    def assert_boundary(self, actual, expected):
        self.assertAlmostEqual(
            (actual - expected).total_seconds(), 0, delta=BOUNDARY_TOLERANCE_SECONDS
        )

    def test_shadow_entry_ends_the_window_before_the_geometric_peak(self):
        (window,) = self.windows()
        self.assert_boundary(window.start, ELEVATION_ENTRY)
        self.assert_boundary(window.end, SHADOW_ENTRY)
        self.assertLess(window.start, window.look_time)
        self.assertLess(window.look_time, SHADOW_ENTRY)
        self.assertLess(
            (SHADOW_ENTRY - window.look_time).total_seconds(), LOOK_TIME_TOLERANCE_SECONDS
        )
        self.assertEqual(window.position, satellite_position(*self.tle, OBSERVER, window.look_time))

    def test_darkness_crossing_can_start_the_window(self):
        (window,) = self.windows(max_solar_elevation=DARKNESS_CROSSING)
        self.assert_boundary(window.start, DARKNESS_ENTRY)
        self.assert_boundary(window.end, SHADOW_ENTRY)

    def test_window_already_open_at_start_and_clipped_to_end(self):
        start = START + timedelta(minutes=1)
        end = start + timedelta(seconds=30)
        (window,) = self.windows(start.astimezone(OFFSET), end.astimezone(OFFSET))
        self.assertEqual(window.start, start)
        self.assertEqual(window.end, end)
        self.assertIs(window.start.tzinfo, timezone.utc)
        self.assertLess(window.start, window.look_time)
        self.assertLess(window.look_time, window.end)

    def test_interval_shorter_than_event_time_precision_can_be_clipped(self):
        start = START + timedelta(minutes=1)
        end = start + SHORT_INTERVAL
        (window,) = self.windows(start, end)
        self.assertEqual((window.start, window.end), (start, end))
        self.assertLess(start, window.look_time)
        self.assertLess(window.look_time, end)

    def test_no_window_when_a_required_condition_fails(self):
        cases = {
            "elevation": {"min_elevation": 30.0},
            "darkness": {"max_solar_elevation": -30.0},
            "illumination": {"start": START + timedelta(minutes=2)},
        }
        for condition, kwargs in cases.items():
            with self.subTest(condition=condition):
                self.assertEqual(self.windows(**kwargs), [])

    def test_prefers_interior_peak_on_a_fully_sunlit_pass(self):
        observer = Observer(40.8939, -83.8917)
        start = datetime.fromisoformat("2014-01-23T12:54:00Z")
        end = datetime.fromisoformat("2014-01-23T12:59:00Z")
        (window,) = self.windows(start, end, min_elevation=30.0,
                                 max_solar_elevation=90.0, observer=observer)
        self.assert_boundary(window.look_time, datetime.fromisoformat("2014-01-23T12:56:27Z"))

    def test_rejects_invalid_intervals_and_thresholds(self):
        cases = [
            {"start": START.replace(tzinfo=None)},
            {"end": END.replace(tzinfo=None)},
            {"end": START},
            {"end": START - timedelta(seconds=1)},
            {"min_elevation": -1.0},
            {"min_elevation": float("nan")},
            {"max_solar_elevation": 91.0},
            {"max_solar_elevation": float("-inf")},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    self.windows(**kwargs)
