import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from callisto.astronomy.orbit import SatellitePosition, VisibilityWindow
from callisto.conditions.weather import CloudHour
from callisto.main import app, forecast_lines
from callisto.planning import tonight
from callisto.providers.open_meteo import ForecastUnavailableError

FIXTURE = Path(__file__).parent / "fixtures" / "celestrak_iss.csv"
MISSING = FIXTURE.with_name("missing-iss.csv")
VENUS_DATE = datetime(2023, 6, 4, 19, tzinfo=timezone.utc)
ISS_DATE = datetime(2014, 1, 23, 1, tzinfo=timezone.utc)
MORNING = datetime(2023, 6, 4, 8, tzinfo=timezone.utc)
CLOUD_CASE_DATE = datetime(2026, 11, 28, 14, tzinfo=timezone.utc)
CLOUDY_HOUR = datetime(2026, 11, 29, 7, tzinfo=timezone.utc)
CLEAR_VISIBILITY_M = 30_000
MODELLED_SKYGLOW = 1.5
MIN_VENUS_LEAD = timedelta(minutes=1)
GREENWICH = {"latitude": 51.4779, "longitude": 0, "timezone": "Europe/London"}
SOUTH_PACIFIC = {"latitude": -30, "longitude": -83.8917, "timezone": "UTC"}


class TonightTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_forecast_stream_yields_viewing_windows_before_computing_highlights(self):
        selection = tonight.TonightRequest(**GREENWICH, include_highlights=True)
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast", side_effect=ForecastUnavailableError),
            patch.object(tonight, "find_highlights", wraps=tonight.find_highlights) as highlights,
            closing(forecast_lines(selection)) as updates,
        ):
            initial = tonight.TonightResponse.model_validate_json(next(updates))
            self.assertTrue(initial.events)
            self.assertIsNone(initial.highlights)
            highlights.assert_not_called()
            self.assertIn('"highlights":[', next(updates))
            highlights.assert_called_once()

    def test_planet_position_returns_uncached_coordinates_and_validates_observer(self):
        path = "/v1/planets/Venus/position"
        coordinates = {"latitude": GREENWICH["latitude"], "longitude": GREENWICH["longitude"]}
        response = self.client.post(path, json=coordinates)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        position = response.json()
        self.assertTrue(0 <= position["azimuth_deg"] < 360)
        self.assertTrue(-90 <= position["elevation_deg"] <= 90)
        self.assertIsInstance(position["daylight"], bool)
        self.assertEqual(self.client.post(path, json={**coordinates, "latitude": 91}).status_code, 422)
        self.assertEqual(self.client.post(path, params=coordinates).status_code, 422)
        self.assertEqual(self.client.get(path).status_code, 405)

    def test_serves_screen_and_usable_venus_window(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("What can I see tonight?", page.text)
        hours = [
            CloudHour(VENUS_DATE.replace(hour=hour), 0, 0, 0, CLEAR_VISIBILITY_M)
            for hour in (20, 21, 22)
        ]
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast", return_value=hours) as fetch,
            patch.object(tonight, "artificial_skyglow", return_value=MODELLED_SKYGLOW) as atlas,
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["iss_status"], "unavailable")
        (event,) = data["events"]
        self.assertEqual(event["target"], "Venus")
        self.assertEqual(event["cloud_factor"], 1.0)
        self.assertEqual(event["cloud_status"], "available")
        self.assertGreater(event["observability"]["score"], 0)
        self.assertEqual(event["observability"]["version"], "preliminary-v5")
        self.assertEqual(event["observability"]["data_status"], "complete")
        self.assertEqual(event["observability"]["transparency_factor"], 1)
        self.assertLess(event["observability"]["skyglow_factor"], 1)
        atlas.assert_called_once()
        self.assertGreaterEqual(event["observability"]["moon_separation_deg"], 0)
        self.assertLessEqual(event["observability"]["moon_separation_deg"], 180)
        self.assertLess(event["window_start"], event["look_time"])
        self.assertLess(event["look_time"], event["window_end"])
        fetch.assert_called_once()

    def test_stale_iss_does_not_hide_venus_when_weather_fails(self):
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=FIXTURE),
            patch.object(tonight, "fetch_cloud_forecast", side_effect=ForecastUnavailableError),
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["iss_status"], "stale")
        self.assertEqual([event["target"] for event in data["events"]], ["Venus"])
        self.assertIsNone(data["events"][0]["cloud_factor"])
        self.assertEqual(data["events"][0]["cloud_status"], "unavailable")
        self.assertIsNone(data["events"][0]["observability"]["score"])

    def test_fresh_iss_snapshot_works_when_current_local_night_crosses_midnight(self):
        with (
            patch.object(tonight, "utc_now", return_value=ISS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=FIXTURE),
            patch.object(tonight, "fetch_cloud_forecast", return_value=[]),
        ):
            response = self.client.post("/v1/tonight", json=SOUTH_PACIFIC)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["observing_date"], "2014-01-22")
        self.assertEqual(data["iss_status"], "ready")
        iss = next(event for event in data["events"] if event["target"] == "ISS")
        self.assertEqual(iss["cloud_status"], "incomplete")

    def test_ranked_windows_precede_incomplete_windows_and_break_ties_by_start(self):
        hours = [VENUS_DATE.replace(hour=hour) for hour in (20, 21, 22, 23)]
        duration = timedelta(minutes=20)
        elevation = 45
        windows = [VisibilityWindow(start, start + duration, start + duration / 2,
                                   SatellitePosition(0, elevation)) for start in hours]
        clouds = [CloudHour(hours[0], 100, 0, 0, CLEAR_VISIBILITY_M)]
        clouds.extend(CloudHour(start, 0, 0, 0) for start in hours[2:])
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "venus_visibility_windows", return_value=list(reversed(windows))),
            patch.object(tonight, "fetch_cloud_forecast", return_value=clouds),
            patch.object(tonight, "artificial_skyglow", return_value=MODELLED_SKYGLOW),
            patch.object(tonight, "moon_conditions", return_value=(SatellitePosition(0, 0), 1)),
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        events = response.json()["events"]
        self.assertEqual([datetime.fromisoformat(event["window_start"]) for event in events],
                         [hours[2], hours[3], hours[0], hours[1]])
        self.assertEqual(events[2]["observability"]["score"], 0)
        self.assertEqual(events[2]["observability"]["data_status"], "complete")
        self.assertIsNone(events[3]["observability"]["score"])

    def test_unknown_visibility_cannot_outrank_a_complete_score(self):
        first, second = [VENUS_DATE.replace(hour=hour) for hour in (20, 21)]
        duration = timedelta(minutes=20)
        position = SatellitePosition(0, 45)
        windows = [VisibilityWindow(start, start + duration, start + duration / 2, position)
                   for start in (first, second)]
        low_cloud_pct = 10
        clouds = [CloudHour(first, 0, 0, 0), CloudHour(second, low_cloud_pct, 0, 0, CLEAR_VISIBILITY_M)]
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "venus_visibility_windows", return_value=windows),
            patch.object(tonight, "fetch_cloud_forecast", return_value=clouds),
            patch.object(tonight, "artificial_skyglow", return_value=MODELLED_SKYGLOW),
            patch.object(tonight, "moon_conditions", return_value=(SatellitePosition(0, 0), 1)),
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        best, provisional = [event["observability"] for event in response.json()["events"]]
        self.assertEqual(best["data_status"], "complete")
        self.assertEqual(provisional["data_status"], "partial")
        self.assertLess(best["score"], provisional["score"])

    def test_no_event_skips_weather(self):
        arctic = {"latitude": 89, "longitude": 0, "timezone": "UTC"}
        with (
            patch.object(tonight, "utc_now", return_value=VENUS_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast") as fetch,
        ):
            response = self.client.post("/v1/tonight", json=arctic)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["events"], [])
        fetch.assert_not_called()

    def test_rejects_invalid_coordinates_and_time_zone(self):
        for invalid in (
            {"latitude": 91}, {"longitude": -181}, {"timezone": "../UTC"},
            {"timezone": "right/Europe/London"}, {"timezone": "posix/Europe/London"},
        ):
            with self.subTest(invalid=invalid):
                response = self.client.post("/v1/tonight", json=GREENWICH | invalid)
                self.assertEqual(response.status_code, 422)

    def test_morning_defaults_to_upcoming_evening_and_allows_previous_night(self):
        with (
            patch.object(tonight, "utc_now", return_value=MORNING),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast", return_value=[]),
        ):
            upcoming = self.client.post("/v1/tonight", json=GREENWICH).json()
            previous = self.client.post("/v1/tonight", json=GREENWICH | {"night": "previous"}).json()
        self.assertEqual(upcoming["observing_date"], "2023-06-04")
        self.assertEqual([event["target"] for event in upcoming["events"]], ["Venus"])
        self.assertEqual(previous["observing_date"], "2023-06-03")
        self.assertEqual(previous["events"], [])

    def test_look_time_moves_away_from_the_overcast_geometric_peak(self):
        hours = [CloudHour(CLOUDY_HOUR.replace(hour=hour), low, 0, 0)
                 for hour, low in [(5, 0), (6, 0), (7, 100)]]
        with (
            patch.object(tonight, "utc_now", return_value=CLOUD_CASE_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast", return_value=hours),
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        (event,) = response.json()["events"]
        self.assertLess(datetime.fromisoformat(event["look_time"]), CLOUDY_HOUR)
        self.assertLess(event["elevation_deg"], 23.2)
        self.assertEqual(event["look_cloud_factor"], 1.0)
        self.assertLess(event["cloud_factor"], 1.0)
        self.assertEqual(event["observability"]["interval_cloud_factor"], 1.0)

    def test_missing_hour_preserves_the_best_known_look_time(self):
        event = self.venus_event_for_clouds([(5, 0), (7, 100)])
        self.assertLess(datetime.fromisoformat(event["look_time"]), CLOUDY_HOUR.replace(hour=6))
        self.assertEqual(event["look_cloud_factor"], 1.0)
        self.assertIsNone(event["cloud_factor"])
        self.assertEqual(event["cloud_status"], "incomplete")
        self.assertEqual(event["observability"]["interval_cloud_factor"], 1.0)
        self.assertGreater(event["observability"]["score"], 0)

    def test_clear_fragment_loses_to_a_longer_usable_venus_interval(self):
        event = self.venus_event_for_clouds([(5, 10), (6, 10), (7, 0)])
        self.assertLessEqual(datetime.fromisoformat(event["look_time"]), CLOUDY_HOUR - MIN_VENUS_LEAD)
        self.assertEqual(event["look_cloud_factor"], 0.9)

    def test_uniform_cloud_forecast_preserves_a_practical_margin_before_the_end(self):
        event = self.venus_event_for_clouds([(5, 0), (6, 0), (7, 0)])
        look_time = datetime.fromisoformat(event["look_time"])
        window_end = datetime.fromisoformat(event["window_end"])
        self.assertGreaterEqual(window_end - look_time, MIN_VENUS_LEAD)

    def venus_event_for_clouds(self, by_hour):
        hours = [CloudHour(CLOUDY_HOUR.replace(hour=hour), low, 0, 0) for hour, low in by_hour]
        with (
            patch.object(tonight, "utc_now", return_value=CLOUD_CASE_DATE),
            patch.object(tonight, "iss_cache_path", return_value=MISSING),
            patch.object(tonight, "fetch_cloud_forecast", return_value=hours),
        ):
            response = self.client.post("/v1/tonight", json=GREENWICH)
        self.assertEqual(response.status_code, 200, response.text)
        (event,) = response.json()["events"]
        return event
