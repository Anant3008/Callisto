import gzip
import socket
import unittest
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from skyfield.api import load_file

from callisto.astronomy.orbit import Observer, satellite_windows
from callisto.conditions.weather import CloudHour, cloud_factor
from callisto.providers import celestrak

FIXTURE = Path(__file__).parent / "fixtures" / "celestrak_iss.csv"
ISS_ID = 25544
OBSERVER = Observer(-30, -83.8917)
START = datetime(2014, 1, 23, 2, 56, tzinfo=timezone.utc)
END = datetime(2014, 1, 23, 3, 1, tzinfo=timezone.utc)
SHADOW_ENTRY = datetime.fromisoformat("2014-01-23T02:57:52.713Z")
WINDOW_TOLERANCE_SECONDS = 0.6
RETRY_DELAY_SECONDS = 14400
RETRY_DATE = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class CelesTrakTests(unittest.TestCase):
    def test_http_error_exposes_retry_after_date_or_delay(self):
        for retry_header in ("Tue, 01 Dec 2026 12:00:00 GMT", str(RETRY_DELAY_SECONDS), "invalid"):
            with self.subTest(retry_header=retry_header), patch.object(
                celestrak._OPENER, "open", side_effect=HTTPError(
                    "https://celestrak.org", 429, "Rate limited", {"Retry-After": retry_header}, None
                )
            ):
                before = datetime.now(timezone.utc)
                with self.assertRaises(celestrak.OrbitalDataUnavailableError) as result:
                    celestrak.fetch_iss()
                retry_at = result.exception.retry_at
                if retry_header.isdigit():
                    delay = timedelta(seconds=RETRY_DELAY_SECONDS)
                    self.assertLessEqual(before + delay, retry_at)
                    self.assertLessEqual(retry_at, datetime.now(timezone.utc) + delay)
                else:
                    self.assertEqual(retry_at, None if retry_header == "invalid" else RETRY_DATE)

    def test_requests_only_iss_csv_and_parses_compressed_response(self):
        body = BytesIO(gzip.compress(FIXTURE.read_bytes()))
        body.headers = {"Content-Encoding": "gzip"}
        with patch.object(celestrak._OPENER, "open", return_value=body) as fetch:
            satellite = celestrak.fetch_iss()
        self.assertEqual(satellite.model.satnum, ISS_ID)
        self.assertTrue(body.closed)
        fetch.assert_called_once()
        request = fetch.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=csv"
        )
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")
        self.assertGreater(fetch.call_args.kwargs["timeout"], 0)

    def test_omm_fixture_produces_a_scorable_pass(self):
        body = BytesIO(FIXTURE.read_bytes())
        body.headers = {}
        with patch.object(celestrak._OPENER, "open", return_value=body):
            satellite = celestrak.fetch_iss()

        ephemeris = load_file(str(files("skyfield_data").joinpath("data/de421.bsp")))
        self.addCleanup(ephemeris.close)
        (window,) = satellite_windows(satellite, OBSERVER, START, END, ephemeris)
        self.assertAlmostEqual(
            (window.end - SHADOW_ENTRY).total_seconds(), 0, delta=WINDOW_TOLERANCE_SECONDS
        )
        hour = CloudHour(START.replace(minute=0), 50, 0, 0)
        self.assertEqual(cloud_factor(window.start, window.end, [hour]), 0.5)

    def test_rejects_missing_wrong_or_malformed_elements(self):
        valid = FIXTURE.read_bytes()
        row = valid.splitlines(keepends=True)[-1]
        for raw in (
            b"No GP data found",
            valid + row,
            valid.replace(b",25544,", b",12345,"),
            valid.replace(b",15.49815350,", b",nan,"),
            valid.replace(b",15.49815350,", b",0,"),
            valid.replace(b"2014-01-20T22:23:04.000416", b"not-a-date"),
            b"\xff",
        ):
            with self.subTest(raw=raw):
                body = BytesIO(raw)
                body.headers = {}
                with patch.object(celestrak._OPENER, "open", return_value=body):
                    with self.assertRaises(celestrak.OrbitalDataError):
                        celestrak.fetch_iss()

    def test_transport_failure_is_reported_without_retry(self):
        for failure in (
            HTTPError("https://celestrak.org", 403, "Forbidden", {}, None),
            HTTPError("https://celestrak.org", 301, "Moved", {}, None),
            URLError("DNS failure"),
            TimeoutError(),
        ):
            with self.subTest(failure=failure), patch.object(
                celestrak._OPENER, "open", side_effect=failure
            ) as fetch:
                with self.assertRaises(celestrak.OrbitalDataUnavailableError):
                    celestrak.fetch_iss()
                fetch.assert_called_once()

    def test_rejects_invalid_or_oversized_compressed_responses(self):
        cases = (
            b"invalid gzip",
            gzip.compress(FIXTURE.read_bytes() * 100),
        )
        for payload in cases:
            with self.subTest(size=len(payload)):
                body = BytesIO(payload)
                body.headers = {"Content-Encoding": "gzip"}
                with patch.object(celestrak._OPENER, "open", return_value=body):
                    with self.assertRaises(celestrak.OrbitalDataError):
                        celestrak.fetch_iss()
                self.assertTrue(body.closed)

    def test_connect_with_family_fallback_prefers_ipv4_and_falls_back(self):
        infos = [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]
        attempts = []

        class FakeSocket:
            def __init__(self, family, *_):
                self.family = family
                self.timeouts = []

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, sockaddr):
                attempts.append((self.family, sockaddr))
                if self.family == socket.AF_INET:
                    raise TimeoutError("v4 timed out")

            def close(self):
                pass

        with (
            patch.object(celestrak.socket, "getaddrinfo", return_value=infos),
            patch.object(celestrak.socket, "socket", side_effect=lambda f, t, p: FakeSocket(f, t, p)),
        ):
            sock = celestrak._connect_with_family_fallback(("celestrak.org", 443), 10.0)

        self.assertEqual(attempts, [
            (socket.AF_INET, ("127.0.0.1", 443)),
            (socket.AF_INET6, ("::1", 443, 0, 0)),
        ])
        self.assertEqual(sock.timeouts[-1], 10.0)
