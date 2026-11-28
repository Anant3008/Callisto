import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from callisto import open_meteo
from callisto.orbit import Observer
from callisto.weather import ForecastDataError, cloud_factor

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "open_meteo_cloud_cover.json"
OBSERVER = Observer(51.4779, 0.0)
START = datetime(2024, 1, 1, 0, 15, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
OFFSET = timezone(timedelta(hours=5, minutes=30))


class OpenMeteoTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(open_meteo, "_cache", {}))

    def test_concurrent_overlapping_requests_share_one_forecast_and_isolate_results(self):
        started, release = Event(), Event()
        wait_seconds = 3

        def respond(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(wait_seconds))
            return BytesIO(FIXTURE_PATH.read_bytes())

        with patch.object(open_meteo.request, "urlopen", side_effect=respond) as fetch:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(open_meteo.fetch_cloud_forecast, OBSERVER, START, END)
                self.assertTrue(started.wait(wait_seconds))
                second = pool.submit(open_meteo.fetch_cloud_forecast, OBSERVER,
                                     START + timedelta(minutes=1), END.astimezone(OFFSET))
                release.set()
                hours = first.result()
                hours.clear()
                self.assertTrue(second.result())
            self.assertTrue(open_meteo.fetch_cloud_forecast(OBSERVER, START, END))
            fetch.assert_called_once()

    def test_expiry_site_and_hour_changes_require_fresh_requests(self):
        ttl = 300
        with (
            patch.object(open_meteo, "monotonic", return_value=0) as clock,
            patch.object(open_meteo.request, "urlopen",
                         side_effect=lambda *a, **kw: BytesIO(FIXTURE_PATH.read_bytes())) as fetch,
        ):
            open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
            clock.return_value = ttl - 1
            open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
            fetch.assert_called_once()
            clock.return_value = ttl
            open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
            open_meteo.fetch_cloud_forecast(Observer(0, 0), START, END)
            open_meteo.fetch_cloud_forecast(OBSERVER, START, END + timedelta(hours=1))
            self.assertEqual(fetch.call_count, 4)

    def test_failed_download_can_retry_and_capacity_eviction_fetches_again(self):
        response = FIXTURE_PATH.read_bytes()
        with (
            patch.object(open_meteo, "_CACHE_LIMIT", 1),
            patch.object(open_meteo.request, "urlopen", side_effect=[
                TimeoutError(), BytesIO(response), BytesIO(response), BytesIO(response),
            ]) as fetch,
        ):
            with self.assertRaises(open_meteo.ForecastUnavailableError):
                open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
            recovered = open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
            open_meteo.fetch_cloud_forecast(Observer(0, 0), START, END)
            self.assertEqual(open_meteo.fetch_cloud_forecast(OBSERVER, START, END), recovered)
            self.assertEqual(fetch.call_count, 4)

    def test_requests_the_hours_overlapping_the_window_and_scores_the_response(self):
        with patch.object(open_meteo.request, "urlopen", return_value=BytesIO(FIXTURE_PATH.read_bytes())) as fetch:
            hours = open_meteo.fetch_cloud_forecast(
                OBSERVER, START.astimezone(OFFSET), END.astimezone(OFFSET)
            )

        fetch.assert_called_once()
        url = urlsplit(fetch.call_args.args[0].full_url)
        self.assertEqual((url.scheme, url.netloc, url.path),
                         ("https", "api.open-meteo.com", "/v1/forecast"))
        self.assertEqual(parse_qs(url.query), {
            "latitude": ["51.4779"],
            "longitude": ["0.0"],
            "hourly": ["cloud_cover_low,cloud_cover_mid,cloud_cover_high,visibility"],
            "timeformat": ["unixtime"],
            "timezone": ["GMT"],
            "start_hour": ["2024-01-01T00:00"],
            "end_hour": ["2024-01-01T01:00"],
        })
        self.assertGreater(fetch.call_args.kwargs["timeout"], 0)
        self.assertAlmostEqual(cloud_factor(START, END, hours), 0.425)

    def test_midnight_end_excludes_next_day_and_a_site_can_cross_midnight(self):
        midnight = START.replace(hour=0, minute=0)
        start = midnight - timedelta(minutes=10)
        for end, expected in ((midnight, "2023-12-31T23:00"), (END, "2024-01-01T01:00")):
            with self.subTest(end=end), patch.object(
                open_meteo.request, "urlopen", return_value=BytesIO(FIXTURE_PATH.read_bytes())
            ) as fetch:
                open_meteo.fetch_cloud_forecast(OBSERVER, start, end)
                query = parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)
                self.assertEqual(query["start_hour"], ["2023-12-31T23:00"])
                self.assertEqual(query["end_hour"], [expected])

    def test_invalid_intervals_fail_before_any_request(self):
        for start, end in ((END, START), (START, START), (START.replace(tzinfo=None), END)):
            with self.subTest(start=start, end=end), patch.object(open_meteo.request, "urlopen") as fetch:
                with self.assertRaises(ValueError):
                    open_meteo.fetch_cloud_forecast(OBSERVER, start, end)
                fetch.assert_not_called()

    def test_transport_failures_report_unavailable(self):
        failures = (
            HTTPError("https://api.open-meteo.com", 429, "Too Many Requests", {}, None),
            HTTPError("https://api.open-meteo.com", 503, "Unavailable", {}, None),
            URLError("DNS failure"),
            TimeoutError(),
            IncompleteRead(b'{"hourly":'),
        )
        for failure in failures:
            with self.subTest(failure=failure), patch.object(open_meteo.request, "urlopen", side_effect=failure):
                with self.assertRaises(open_meteo.ForecastUnavailableError):
                    open_meteo.fetch_cloud_forecast(OBSERVER, START, END)

    def test_invalid_json_or_forecast_schema_is_reported_as_bad_data(self):
        for body in (b"<html>", b"\xff", b'{"hourly":{}}', b'{"error":true}'):
            with self.subTest(body=body), patch.object(open_meteo.request, "urlopen", return_value=BytesIO(body)):
                with self.assertRaises(ForecastDataError):
                    open_meteo.fetch_cloud_forecast(OBSERVER, START, END)

    def test_missing_hours_stay_unknown(self):
        payload = json.loads(FIXTURE_PATH.read_bytes())
        payload["hourly"] = {key: values[:1] for key, values in payload["hourly"].items()}
        with patch.object(
            open_meteo.request, "urlopen", return_value=BytesIO(json.dumps(payload).encode())
        ):
            hours = open_meteo.fetch_cloud_forecast(OBSERVER, START, END)
        self.assertIsNone(cloud_factor(START, END, hours))
