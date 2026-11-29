import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from callisto.conditions.weather import CloudHour
from callisto.main import app
from callisto.planning import nearby, tonight
from callisto.planning.tonight import TonightRequest

ELEMENTS = Path(__file__).parent / "fixtures" / "celestrak_iss.csv"
NOW = datetime(2014, 1, 23, 11, 0, tzinfo=timezone.utc)
PASS_START = NOW + timedelta(minutes=18, seconds=22, microseconds=616468)
PASS_END = NOW + timedelta(minutes=21, seconds=48)
EARLY_TRAVEL_SECONDS = 15 * 60
LATE_TRAVEL_SECONDS = 21 * 60
SETUP_SECONDS = 30
HOME_CLOUD = 90
CLEAR_VISIBILITY_M = 30_000
ATLAS_VALUE = 0.2


class NearbyReplayTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.home = TonightRequest(latitude=40.8939, longitude=-83.8917,
                                          timezone="America/New_York")
        self.catalog = nearby.PilotCatalog(
            origin=self.home, sites=[
                self.site("late-site", 41, -84, LATE_TRAVEL_SECONDS),
                self.site("reachable-site", 40.7, -83.7, EARLY_TRAVEL_SECONDS),
            ],
        )

    def site(self, site_id, latitude, longitude, travel_seconds, *, opens=NOW, closes=PASS_END):
        return nearby.PilotSite(id=site_id, name=site_id, latitude=latitude, longitude=longitude,
                                travel_seconds=travel_seconds, opens_at=opens, closes_at=closes)

    def forecast(self, observer, *_):
        low_cloud = HOME_CLOUD if observer.latitude_deg == self.home.latitude else 0
        return [CloudHour(NOW, low_cloud, 0, 0, CLEAR_VISIBILITY_M)]

    def compare(self, *, setup_seconds=SETUP_SECONDS, forecast=None, radius_km=50, pass_start=PASS_START):
        selection = nearby.NearbyRequest(
            **self.home.model_dump(), pass_start=pass_start,
            setup_seconds=setup_seconds, radius_km=radius_km,
        )
        with (
            patch.object(nearby, "utc_now", return_value=NOW),
            patch.object(nearby, "iss_cache_path", return_value=ELEMENTS),
            patch.object(nearby, "load_pilot_catalog", return_value=self.catalog),
            patch.object(nearby, "fetch_cloud_forecast", side_effect=forecast or self.forecast),
            patch.object(nearby, "artificial_skyglow", return_value=ATLAS_VALUE),
        ):
            response = self.client.post("/v1/nearby", json=selection.model_dump(mode="json"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def test_replays_a_real_pass_and_rescores_after_setup(self):
        result = self.compare()
        self.assertEqual(result["status"], "go")
        self.assertEqual(result["site"]["id"], "reachable-site")
        self.catalog.sites = self.catalog.sites[:1]
        clipped = self.compare()
        self.assertEqual(clipped["status"], "go")
        self.assertEqual(clipped["site"]["id"], "late-site")
        self.assertEqual(datetime.fromisoformat(clipped["event"]["window_start"]),
                         NOW + timedelta(seconds=LATE_TRAVEL_SECONDS + SETUP_SECONDS))
        self.assertLess(clipped["event"]["observability"]["score"],
                        result["event"]["observability"]["score"])
        self.assertGreaterEqual(datetime.fromisoformat(clipped["event"]["look_time"]),
                                datetime.fromisoformat(clipped["event"]["window_start"]))

    def test_short_fragment_and_closed_site_are_rejected(self):
        self.catalog.sites[1] = self.site("closed", 40.7, -83.7, EARLY_TRAVEL_SECONDS,
                                          closes=PASS_START)
        setup_seconds = 40
        self.assertEqual(self.compare(setup_seconds=setup_seconds)["status"], "stay_home")

    def test_incomplete_home_weather_cannot_support_an_improvement_claim(self):
        result = self.compare(forecast=lambda observer, *bounds: (
            [] if observer.latitude_deg == self.home.latitude else self.forecast(observer, *bounds)
        ))
        self.assertEqual(result["status"], "insufficient_data")
        self.assertIsNone(result["site"])

    def test_a_tie_or_sites_outside_the_radius_favor_home(self):
        result = self.compare(forecast=lambda *_: [CloudHour(NOW, 0, 0, 0, CLEAR_VISIBILITY_M)])
        self.assertEqual(result["status"], "stay_home")
        self.assertEqual(self.compare(radius_km=1)["status"], "stay_home")

    def test_unconfigured_origin_leaves_local_forecast_available(self):
        self.catalog = None
        self.assertEqual(self.compare()["status"], "no_coverage")

    def test_unmatched_pass_cannot_trigger_a_site_lookup(self):
        unrelated = NOW + timedelta(minutes=5)
        self.assertEqual(self.compare(pass_start=unrelated)["status"], "pass_unavailable")

    def test_catalog_loader_validates_disk_configuration(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sites.json"
            path.write_text(self.catalog.model_dump_json(), encoding="utf-8")
            with patch.dict("os.environ", {"CALLISTO_NEARBY_CATALOG": str(path)}):
                self.assertEqual(nearby.load_pilot_catalog(), self.catalog)
                path.write_text("{}", encoding="utf-8")
                self.assertIsNone(nearby.load_pilot_catalog())

    def test_local_forecast_advertises_nearby_only_for_covered_origin(self):
        with (
            patch.object(nearby, "load_pilot_catalog", return_value=self.catalog),
            patch.object(tonight, "utc_now", return_value=NOW),
            patch.object(tonight, "iss_cache_path", return_value=ELEMENTS),
            patch.object(tonight, "fetch_cloud_forecast", return_value=[]),
        ):
            home = self.home.model_copy(update={"night": "previous"})
            response = self.client.post("/v1/tonight", json=home.model_dump(mode="json"))
            self.assertTrue(response.json()["nearby_available"])
            self.catalog.origin.latitude += 1
            response = self.client.post("/v1/tonight", json=home.model_dump(mode="json"))
            self.assertFalse(response.json()["nearby_available"])
