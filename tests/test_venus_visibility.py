import json
import unittest
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo

from skyfield.api import load_file

from callisto.astronomy.orbit import Observer, VisibilityWindow, venus_visibility_windows

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "venus_greenwich.json"
BOUNDARY_TOLERANCE = 0.6
ANGLE_TOLERANCE = 0.01
LOOK_TIME_TOLERANCE = timedelta(seconds=1)
CLIP_DURATION = timedelta(minutes=15)
SHORT_INTERVAL = timedelta(microseconds=2)


class VenusVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.observer = Observer(**cls.fixture["observer"])
        cls.ephemeris = load_file(str(files("skyfield_data").joinpath("data/de421.bsp")))
        cls.addClassCleanup(cls.ephemeris.close)

    def windows(self, start, end, observer=None, **thresholds):
        return venus_visibility_windows(
            observer or self.observer, start, end, self.ephemeris, **thresholds
        )

    def assert_reference_window(self, sample, zone=timezone.utc):
        start = datetime.fromisoformat(sample["start"]).astimezone(zone)
        end = datetime.fromisoformat(sample["end"]).astimezone(zone)
        (window,) = self.windows(start, end)
        self.assertIsInstance(window, VisibilityWindow)
        self.assertIs(window.start.tzinfo, timezone.utc)
        for actual, key in [(window.start, "window_start"), (window.end, "window_end")]:
            error = (actual - datetime.fromisoformat(sample[key])).total_seconds()
            self.assertAlmostEqual(error, 0, delta=BOUNDARY_TOLERANCE)
        self.assertLess(window.start, window.look_time)
        self.assertLess(window.look_time, window.end)
        return window

    def test_evening_window_starts_at_twilight_and_ends_at_elevation_limit(self):
        window = self.assert_reference_window(self.fixture["evening"])
        self.assertLess(window.look_time - window.start, LOOK_TIME_TOLERANCE)

    def test_morning_window_remains_in_the_request_that_crossed_local_midnight(self):
        window = self.assert_reference_window(self.fixture["morning"], ZoneInfo("Europe/London"))
        self.assertLess(window.end - window.look_time, LOOK_TIME_TOLERANCE)

    def test_clips_to_requested_interval_and_returns_reference_direction(self):
        sample = self.fixture["evening"]
        start = datetime.fromisoformat(sample["direction_utc"])
        end = start + CLIP_DURATION
        (window,) = self.windows(start, end)
        self.assertEqual((window.start, window.end), (start, end))
        self.assertEqual(window.look_time, datetime.fromisoformat(sample["reference_look_utc"]))
        self.assertAlmostEqual(window.position.azimuth_deg, sample["azimuth_deg"], delta=ANGLE_TOLERANCE)
        self.assertAlmostEqual(window.position.elevation_deg, sample["elevation_deg"], delta=ANGLE_TOLERANCE)

    def test_returns_no_window_when_either_threshold_excludes_venus(self):
        start = datetime.fromisoformat(self.fixture["evening"]["start"])
        end = datetime.fromisoformat(self.fixture["evening"]["end"])
        for thresholds in ({"min_elevation_deg": 90.0}, {"max_solar_elevation_deg": -30.0}):
            with self.subTest(thresholds=thresholds):
                self.assertEqual(self.windows(start, end, **thresholds), [])

    def test_polar_daylight_produces_no_window_with_no_twilight_crossing(self):
        start = datetime.fromisoformat("2023-06-21T00:00:00Z")
        end = start + timedelta(days=1)
        tromso = Observer(69.6492, 18.9553)
        self.assertEqual(self.windows(start, end, tromso), [])
        self.assertTrue(self.windows(start, end, tromso, max_solar_elevation_deg=90.0))

    def test_accepts_repeated_local_hour_during_dst_fall_back(self):
        zone = ZoneInfo("Europe/London")
        start = datetime(2023, 10, 29, 1, 15, tzinfo=zone)
        end = start.replace(fold=1)
        utc_result = self.windows(start.astimezone(timezone.utc), end.astimezone(timezone.utc))
        self.assertEqual(self.windows(start, end), utc_result)

    def test_returns_separate_ordered_windows_across_two_nights(self):
        sample = self.fixture["evening"]
        start = datetime.fromisoformat(sample["start"])
        end = datetime.fromisoformat(sample["end"]) + timedelta(days=1)
        first, second = self.windows(start, end)
        self.assertLess(first.end, second.start)
        self.assertEqual(second.start.date(), first.start.date() + timedelta(days=1))

    def test_can_clip_a_window_shorter_than_the_event_search_precision(self):
        start = datetime.fromisoformat(self.fixture["evening"]["direction_utc"])
        end = start + SHORT_INTERVAL
        (window,) = self.windows(start, end)
        self.assertEqual((window.start, window.end), (start, end))
        self.assertLess(start, window.look_time)
        self.assertLess(window.look_time, end)

    def test_rejects_invalid_bounds_and_thresholds(self):
        start = datetime.fromisoformat(self.fixture["evening"]["start"])
        end = datetime.fromisoformat(self.fixture["evening"]["end"])
        cases = [
            (end, start, {}),
            (start, start, {}),
            (start.replace(tzinfo=None), end, {}),
            (start, end.replace(tzinfo=None), {}),
            (start, end, {"min_elevation_deg": float("nan")}),
            (start, end, {"min_elevation_deg": -1.0}),
            (start, end, {"max_solar_elevation_deg": 91.0}),
            (start, end, {"max_solar_elevation_deg": float("-inf")}),
        ]
        for first, last, thresholds in cases:
            with self.subTest(first=first, last=last, thresholds=thresholds):
                with self.assertRaises(ValueError):
                    self.windows(first, last, **thresholds)
