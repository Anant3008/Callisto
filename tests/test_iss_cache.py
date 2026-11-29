import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from callisto.providers import iss_cache
from callisto.providers.celestrak import OrbitalDataError, OrbitalDataUnavailableError

FIXTURE = Path(__file__).parent / "fixtures" / "celestrak_iss.csv"
CLOCK = datetime(2014, 1, 23, 1, tzinfo=timezone.utc)
OLD = CLOCK - timedelta(hours=3)
WAIT_SECONDS = 5


class IssCacheTests(unittest.TestCase):
    def test_refresh_publishes_validated_csv_and_skips_recent_file(self):
        content = FIXTURE.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "iss.csv"
            with patch.object(iss_cache, "download_iss_csv", return_value=content) as fetch:
                self.assertTrue(iss_cache.refresh_iss_cache(path))
                self.assertFalse(iss_cache.refresh_iss_cache(path))
                fetch.assert_called_once()
            self.assertEqual(path.read_bytes(), content)

    def test_failed_refresh_preserves_previous_snapshot(self):
        content = FIXTURE.read_bytes()
        cases = [
            ({"return_value": b"not an orbital record"}, OrbitalDataError),
            ({"side_effect": OrbitalDataUnavailableError}, OrbitalDataUnavailableError),
        ]
        for behavior, error in cases:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "iss.csv"
                path.write_bytes(content)
                os.utime(path, (OLD.timestamp(), OLD.timestamp()))
                with patch.object(iss_cache, "download_iss_csv", **behavior) as fetch:
                    with self.assertRaises(error):
                        iss_cache.refresh_iss_cache(path)
                    self.assertFalse(iss_cache.refresh_iss_cache(path))
                    fetch.assert_called_once()
                    self.assertEqual(path.read_bytes(), content)

    def test_retry_after_persists_beyond_normal_cooldown(self):
        retry_at = datetime.now(timezone.utc) + timedelta(days=1)
        error = OrbitalDataUnavailableError("CelesTrak returned HTTP 429", retry_at=retry_at)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "iss.csv"
            with patch.object(iss_cache, "download_iss_csv", side_effect=error) as fetch:
                with self.assertRaises(OrbitalDataUnavailableError):
                    iss_cache.refresh_iss_cache(path)
                attempt = path.with_name("iss.csv.checked")
                os.utime(attempt, (OLD.timestamp(), OLD.timestamp()))
                self.assertFalse(iss_cache.refresh_iss_cache(path))
                fetch.assert_called_once()

                attempt.write_text(OLD.isoformat(), encoding="ascii")
                os.utime(attempt, (OLD.timestamp(), OLD.timestamp()))
                with self.assertRaises(OrbitalDataUnavailableError):
                    iss_cache.refresh_iss_cache(path)
                self.assertEqual(fetch.call_count, 2)

    def test_overlapping_refreshes_download_only_once(self):
        content = FIXTURE.read_bytes()
        started, release = Event(), Event()

        def download():
            started.set()
            self.assertTrue(release.wait(WAIT_SECONDS))
            return content

        with tempfile.TemporaryDirectory() as directory, ThreadPoolExecutor(2) as pool:
            path = Path(directory) / "iss.csv"
            with patch.object(iss_cache, "download_iss_csv", side_effect=download) as fetch:
                first = pool.submit(iss_cache.refresh_iss_cache, path)
                self.assertTrue(started.wait(WAIT_SECONDS))
                second = pool.submit(iss_cache.refresh_iss_cache, path)
                try:
                    self.assertFalse(second.result(timeout=WAIT_SECONDS))
                finally:
                    release.set()
                self.assertTrue(first.result(timeout=WAIT_SECONDS))
                fetch.assert_called_once()

    def test_refresh_keeps_newer_or_equal_epoch_and_throttles_the_next_fetch(self):
        content = FIXTURE.read_bytes()
        older = content.replace(b"2014-01-20T", b"2014-01-19T")
        for candidate in (older, content):
            with self.subTest(candidate=candidate), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "iss.csv"
                path.write_bytes(content)
                os.utime(path, (OLD.timestamp(), OLD.timestamp()))
                with patch.object(iss_cache, "download_iss_csv", return_value=candidate) as fetch:
                    self.assertFalse(iss_cache.refresh_iss_cache(path))
                    self.assertFalse(iss_cache.refresh_iss_cache(path))
                    fetch.assert_called_once()
                self.assertEqual(path.read_bytes(), content)
                self.assertEqual(path.stat().st_mtime, OLD.timestamp())
