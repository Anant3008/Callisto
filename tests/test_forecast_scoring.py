import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from callisto.conditions.weather import CloudHour, ForecastDataError, cloud_factor, cloud_look_time, parse_cloud_forecast

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "open_meteo_cloud_cover.json"
FIRST_HOUR = datetime(2024, 1, 1, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
QUARTER_HOUR = HOUR / 4
OFFSET = timezone(timedelta(hours=5, minutes=30))


class ForecastScoringTests(unittest.TestCase):
    def setUp(self):
        self.response = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        self.hours = parse_cloud_forecast(self.response)

    def test_short_window_spanning_a_forecast_change_prefers_clear_minutes(self):
        boundary = FIRST_HOUR + HOUR
        minute = timedelta(minutes=1)
        start, end = boundary - minute, boundary + minute
        for clear_first in (True, False):
            with self.subTest(clear_first=clear_first):
                hours = [
                    CloudHour(FIRST_HOUR, 0 if clear_first else 100, 0, 0),
                    CloudHour(boundary, 100 if clear_first else 0, 0, 0),
                ]
                look, factor = cloud_look_time(start, end, end, hours, end - start)
                self.assertEqual(factor, 1)
                self.assertGreaterEqual(look, start)
                self.assertLessEqual(look, end - minute)
                self.assertEqual(look < boundary, clear_first)

    def test_prefers_good_visibility_over_clear_but_foggy_air(self):
        boundary = FIRST_HOUR + HOUR
        minimum_duration = timedelta(minutes=2)
        clear_visibility = 30_000
        for later_cloud in (0, 10):
            with self.subTest(later_cloud=later_cloud):
                hours = [
                    CloudHour(FIRST_HOUR, 0, 0, 0, 0),
                    CloudHour(boundary, later_cloud, 0, 0, clear_visibility),
                ]
                look, factor = cloud_look_time(
                    FIRST_HOUR, boundary + QUARTER_HOUR,
                    FIRST_HOUR + QUARTER_HOUR, hours, minimum_duration,
                )
                self.assertGreaterEqual(look, boundary)
                self.assertAlmostEqual(factor, hours[1].factor)

    def test_parses_cloud_percentages_and_utc_timestamps(self):
        self.assertEqual(self.hours[0], CloudHour(FIRST_HOUR, 0, 0, 100))
        self.assertIsNone(self.hours[2].mid_pct)

    def test_uses_strongest_layer_penalty(self):
        cases = (
            (CloudHour(FIRST_HOUR, 0, 0, 0), 1.0),
            (CloudHour(FIRST_HOUR, 0, 100, 0), 0.2),
            (CloudHour(FIRST_HOUR, 0, 0, 100), 0.5),
            (CloudHour(FIRST_HOUR, 100, 0, 0), 0.0),
        )
        for sample, expected in cases:
            with self.subTest(sample=sample):
                self.assertAlmostEqual(cloud_factor(FIRST_HOUR, FIRST_HOUR + HOUR, [sample]), expected)

    def test_thicker_low_cloud_cannot_improve_conditions(self):
        sample = self.hours[0]
        factors = [
            cloud_factor(FIRST_HOUR, FIRST_HOUR + HOUR, [replace(sample, low_pct=pct)])
            for pct in (0, 10, 60, 100)
        ]
        self.assertEqual(factors, sorted(factors, reverse=True))

    def test_weights_only_the_time_overlapping_each_hour(self):
        # 45 minutes at 0.5 and 15 minutes at 0.2.
        start = (FIRST_HOUR + QUARTER_HOUR).astimezone(OFFSET)
        end = (FIRST_HOUR + HOUR + QUARTER_HOUR).astimezone(OFFSET)
        self.assertAlmostEqual(cloud_factor(start, end, self.hours), 0.425)

    def test_exact_end_boundary_does_not_require_the_following_hour(self):
        start = FIRST_HOUR + HOUR
        self.assertAlmostEqual(cloud_factor(start, start + HOUR, self.hours), 0.2)

    def test_missing_layer_hour_or_forecast_yields_an_unknown_factor(self):
        cases = {
            "no forecast": (FIRST_HOUR, FIRST_HOUR + HOUR, []),
            "missing cloud layer": (FIRST_HOUR + HOUR, FIRST_HOUR + 3 * HOUR, self.hours),
            "missing hour": (FIRST_HOUR + 3 * HOUR, FIRST_HOUR + 5 * HOUR, self.hours),
            "missing final hour": (FIRST_HOUR + 5 * HOUR, FIRST_HOUR + 7 * HOUR, self.hours),
            "missing first hour": (FIRST_HOUR - QUARTER_HOUR, FIRST_HOUR + HOUR, self.hours),
        }
        for label, args in cases.items():
            with self.subTest(label=label):
                self.assertIsNone(cloud_factor(*args))

    def test_overcast_is_distinct_from_missing_data(self):
        start = FIRST_HOUR + 4 * HOUR
        self.assertEqual(cloud_factor(start, start + HOUR, self.hours), 0.0)

    def test_duplicate_hours_cannot_override_a_forecast(self):
        sample = self.hours[0]
        with self.assertRaises(ForecastDataError):
            cloud_factor(FIRST_HOUR, FIRST_HOUR + HOUR, [sample, replace(sample, low_pct=100)])

    def test_clips_an_hour_at_the_last_representable_datetime(self):
        end = datetime.max.replace(tzinfo=timezone.utc)
        start = end.replace(minute=0, second=0, microsecond=0)
        self.assertEqual(cloud_factor(start, end, [CloudHour(start, 0, 0, 0)]), 1.0)

    def test_rejects_invalid_window_bounds(self):
        for start, end in (
            (FIRST_HOUR, FIRST_HOUR),
            (FIRST_HOUR + HOUR, FIRST_HOUR),
            (FIRST_HOUR.replace(tzinfo=None), FIRST_HOUR + HOUR),
            (FIRST_HOUR, (FIRST_HOUR + HOUR).replace(tzinfo=None)),
        ):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    cloud_factor(start, end, self.hours)

    def test_rejects_provider_errors_and_malformed_responses(self):
        hourly = self.response["hourly"]
        cases = [
            {"error": True, "reason": "Too many requests"},
            {},
            {"hourly": dict(hourly, cloud_cover_mid=[])},
            {"hourly": dict(hourly, cloud_cover_low=[True, 80, 10, 100, 10])},
            {"hourly": dict(hourly, cloud_cover_low=[-1, 80, 10, 100, 10])},
            {"hourly": dict(hourly, cloud_cover_low=[101, 80, 10, 100, 10])},
            {"hourly": dict(hourly, cloud_cover_low=[float("nan"), 80, 10, 100, 10])},
            {"hourly": dict(hourly, time=[1704067201, *hourly["time"][1:]])},
            {"hourly": dict(hourly, time=[10**30, *hourly["time"][1:]])},
            {"hourly": dict(hourly, time=[hourly["time"][1], *hourly["time"][1:]])},
            {"hourly": dict(hourly, time=list(reversed(hourly["time"])))},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ForecastDataError):
                    parse_cloud_forecast(payload)

    def test_optional_surface_visibility_preserves_cloud_data(self):
        count = len(self.hours)
        value = 12_000
        self.response["hourly"]["visibility"] = [value, -1, True, float("inf"), None][:count]
        hours = parse_cloud_forecast(self.response)
        self.assertEqual(hours[0].visibility_m, value)
        self.assertTrue(all(hour.visibility_m is None for hour in hours[1:]))
        self.assertEqual(hours[0].factor, self.hours[0].factor)
