import json
import os
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import HttpUrl

from callisto import main as callisto_main
from callisto.astronomy.orbit import Observer, SatellitePosition, VisibilityWindow
from callisto.conditions.scoring import Observability
from callisto.conditions.weather import CloudHour
from callisto.main import app
from callisto.planning import discovery, highlights as planet_highlights, nearby, planet_history, site_scoring, tonight
from callisto.planning.eclipses import local_eclipses, worldwide_eclipses
from callisto.planning.highlights import HighlightSource, find_highlights, viewing_score
from callisto.planning.meteor_showers import meteor_showers
from callisto.planning.tonight import TonightRequest, TonightResponse, ViewingEvent

VENUS_DATE = datetime(2023, 6, 4, 20, 30, tzinfo=timezone.utc)
PADUA_DATE = datetime(2026, 1, 15, 20, 0, tzinfo=timezone.utc)
ISS_DATE = datetime(2014, 1, 23, 11, 18, 22, tzinfo=timezone.utc)
GEMINIDS_PREVIEW_DATE = datetime(2026, 12, 2, tzinfo=timezone.utc)
FUTURE_NEW_YEARS_EVE = datetime(2028, 12, 31, 18, tzinfo=timezone.utc)
FUTURE_QUADRANTIDS_PEAK = date(2029, 1, 3)
OVERNIGHT = timedelta(hours=12)
FEBRUARY_ECLIPSE_START = datetime(2027, 2, 20, 21, 12, tzinfo=timezone.utc)
FEBRUARY_ECLIPSE_PEAK = datetime(2027, 2, 20, 23, 13, tzinfo=timezone.utc)
AUGUST_ECLIPSE_PREVIEW = datetime(2027, 8, 1, tzinfo=timezone.utc)
NASA_TIMING_TOLERANCE = timedelta(minutes=2)
ELEMENTS = Path(__file__).parent / "fixtures" / "celestrak_iss.csv"
CLEAR_VISIBILITY_M = 30_000
CLEAR_SKYGLOW = 0.3
CLOSE_SEPARATION = 0.2
HIGH_ALTITUDE = 45.0
PADUA = {"latitude": 45.4064, "longitude": 11.8768, "timezone": "Europe/Rome"}


class HighlightsAndHistoryTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_recurring_meteor_shower_previews_and_local_windows_cross_new_year(self):
        start = FUTURE_NEW_YEARS_EVE
        with patch.object(callisto_main, "utc_now", return_value=start):
            worldwide = self.client.get("/v1/sky-events")
        self.assertEqual(worldwide.status_code, 200)
        preview = next(event for event in worldwide.json() if event["name"] == "Quadrantids")
        self.assertEqual(preview["peak_night"], FUTURE_QUADRANTIDS_PEAK.isoformat())
        self.assertIsNone(preview["window_start"])

        with closing(tonight.open_ephemeris()) as ephemeris:
            events = meteor_showers(start.date(), start, start + OVERNIGHT, Observer(51.4779, 0), ephemeris)
        local = next(event for event in events if event.name == "Quadrantids")
        self.assertEqual(local.peak_night, FUTURE_QUADRANTIDS_PEAK)
        self.assertIsNotNone(local.window_start)
        self.assertGreater(local.window_end, local.window_start)

    def test_viewing_score_caps_without_skyglow_and_rejects_overcast(self):
        self.assertIsNone(viewing_score(CLOSE_SEPARATION, HIGH_ALTITUDE, None, CLEAR_VISIBILITY_M, None))
        self.assertEqual(viewing_score(CLOSE_SEPARATION, HIGH_ALTITUDE, 0.2, CLEAR_VISIBILITY_M, CLEAR_SKYGLOW), 0)
        without_atlas = viewing_score(CLOSE_SEPARATION, HIGH_ALTITUDE, 1.0, CLEAR_VISIBILITY_M, None)
        with_atlas = viewing_score(CLOSE_SEPARATION, HIGH_ALTITUDE, 1.0, CLEAR_VISIBILITY_M, CLEAR_SKYGLOW)
        assert without_atlas is not None and with_atlas is not None
        self.assertEqual(without_atlas, 8)
        self.assertGreater(with_atlas, without_atlas)

    def test_find_highlights_ranks_close_planetary_pairs(self):
        observer = Observer(51.4779, 0.0)
        window = VisibilityWindow(
            VENUS_DATE,
            VENUS_DATE + timedelta(minutes=20),
            VENUS_DATE + timedelta(minutes=10),
            SatellitePosition(270.0, 30.0),
        )
        hours = [CloudHour(VENUS_DATE.replace(minute=0), 0, 0, 0, CLEAR_VISIBILITY_M)]
        with (
            closing(tonight.open_ephemeris()) as ephemeris,
            patch.object(
                planet_highlights,
                "planet_observation",
                side_effect=lambda body, *_: (
                    SatellitePosition(200.0, 35.0 if body == "Venus" else 36.0),
                    -2.0,
                ),
            ),
            patch.object(
                planet_highlights,
                "moon_conditions",
                return_value=(SatellitePosition(10.0, -10.0), 0.1),
            ),
        ):
            highlights = find_highlights(
                [("Venus", window), ("Jupiter", window)],
                observer,
                ephemeris,
                hours,
                CLEAR_SKYGLOW,
            )
        self.assertEqual(len(highlights), 1)
        self.assertEqual({highlights[0].planet, highlights[0].companion}, {"Venus", "Jupiter"})
        score = highlights[0].score
        assert score is not None
        self.assertGreaterEqual(score, 8)

    def test_match_stories_matches_padua_and_custom_catalog(self):
        event = ViewingEvent(
            target="Jupiter",
            window_start=PADUA_DATE,
            window_end=PADUA_DATE + timedelta(hours=2),
            look_time=PADUA_DATE,
            azimuth_deg=140.0,
            elevation_deg=45.0,
            cloud_status="available",
            cloud_factor=1.0,
            look_cloud_factor=1.0,
            observability=Observability(
                score=80,
                elevation_factor=0.8,
                interval_cloud_factor=1.0,
                moonlight_penalty=0.0,
                moon_separation_deg=90.0,
                transparency_factor=1.0,
                skyglow_factor=0.9,
                data_status="complete",
            ),
        )
        request = TonightRequest(**PADUA, include_additional_planets=True, include_highlights=True)
        response = TonightResponse(
            observing_date=date(2026, 1, 15),
            timezone="Europe/Rome",
            iss_status="unavailable",
            iss_epoch=None,
            events=[event],
            highlights=[],
        )
        stories = planet_history.match_stories(request, response)
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].place, "Padua, Italy")

        with TemporaryDirectory() as directory:
            catalog_path = Path(directory) / "stories.json"
            custom = planet_history.ReviewedStory(
                planet="Jupiter",
                place="Closer Observatory",
                latitude=45.4064,
                longitude=11.8768,
                occurred_on=date(1700, 1, 12),
                headline="Closer historical note",
                fact="Recorded near the exact origin.",
                line="Closer stars above Padua.",
                source=HighlightSource(url=HttpUrl("https://example.org/story"), title="Archive"),
            )
            catalog_path.write_text(json.dumps([custom.model_dump(mode="json")]), encoding="utf-8")
            with patch.dict("os.environ", {"CALLISTO_PLANET_HISTORY_CATALOG": str(catalog_path)}):
                custom_stories = planet_history.match_stories(request, response)
        self.assertEqual(custom_stories[0].place, "Closer Observatory")

    def test_lunar_eclipse_window_is_clipped_by_local_moonrise(self):
        with closing(tonight.open_ephemeris()) as ephemeris:
            london, new_york, sydney = (
                next(e for e in local_eclipses(FEBRUARY_ECLIPSE_START, site, ephemeris) if e.kind == "lunar")
                for site in (Observer(51.48, 0), Observer(40.71, -74), Observer(-33.87, 151.21))
            )
        self.assertLess(abs(london.maximum - FEBRUARY_ECLIPSE_PEAK), NASA_TIMING_TOLERANCE)
        self.assertLess(abs(london.window_start - FEBRUARY_ECLIPSE_START), NASA_TIMING_TOLERANCE)
        self.assertLess(london.window_start, new_york.window_start)
        self.assertLess(new_york.window_start, new_york.maximum)
        self.assertEqual(new_york.window_end, london.window_end)
        self.assertEqual(sydney.local_status, "not_visible")
        self.assertIsNone(sydney.window_start)

    def test_solar_eclipse_reports_total_partial_or_not_visible_by_location(self):
        with closing(tonight.open_ephemeris()) as ephemeris:
            luxor, london, sydney = (
                next(e for e in local_eclipses(AUGUST_ECLIPSE_PREVIEW, site, ephemeris) if e.kind == "solar")
                for site in (Observer(25.7, 32.6), Observer(51.48, 0), Observer(-33.87, 151.21))
            )
        self.assertEqual((luxor.local_status, luxor.local_phase, luxor.obscuration), ("visible", "total", 1))
        self.assertEqual((london.local_status, london.local_phase), ("visible", "partial"))
        self.assertEqual(sydney.local_status, "not_visible")
        predicted = worldwide_eclipses(datetime(2028, 1, 1, tzinfo=timezone.utc))
        self.assertIn(date(2028, 1, 26), [e.maximum.date() for e in predicted if e.kind == "solar"])

    def test_web_routes_serve_landing_forecast_and_discovery_endpoint(self):
        landing = self.client.get("/")
        forecast = self.client.get("/forecast")
        self.assertEqual(landing.status_code, 200)
        self.assertEqual(forecast.status_code, 200)
        self.assertIn("Plan tonight’s sky", landing.text)
        self.assertIn("Worldwide sky events", forecast.text)
        self.assertIn("Use my location", forecast.text)
        with patch.object(callisto_main, "utc_now", return_value=GEMINIDS_PREVIEW_DATE):
            worldwide = self.client.get("/v1/sky-events")
        self.assertEqual(worldwide.status_code, 200)
        self.assertEqual(worldwide.json()[0]["name"], "Geminids")
        self.assertIsNone(worldwide.json()[0]["window_start"])
        self.assertEqual([event["kind"] for event in worldwide.json() if "kind" in event], ["solar", "lunar"])

        mock_discovery = {
            "attribution": "OSM",
            "candidates": [],
            "iss_scoring": {"status": "ranked", "sites": []},
            "agent_evidence": {"status": "not_configured", "attempts": []},
        }
        with patch.object(callisto_main, "discover_and_score", return_value=mock_discovery):
            ok = self.client.post("/v1/sites/discover", json={**PADUA, "pass_start": ISS_DATE.isoformat()})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["agent_evidence"]["status"], "not_configured")

        with patch.object(callisto_main, "discover_and_score", side_effect=discovery.DiscoveryUnavailable("Overpass down")):
            down = self.client.post("/v1/sites/discover", json={**PADUA, "pass_start": ISS_DATE.isoformat()})
        self.assertEqual(down.status_code, 503)

    def test_site_scoring_flags_eligible_and_below_threshold_sites(self):
        home = Observer(40.8939, -83.8917)
        points = [
            site_scoring.ScoringPoint(
                id="clear-park",
                latitude=40.7,
                longitude=-83.7,
                kind="park_entrance",
                travel_status="drivable",
            ),
            site_scoring.ScoringPoint(
                id="equal-park",
                latitude=40.9,
                longitude=-83.89,
                kind="viewpoint",
                travel_status="walkable",
            ),
        ]
        now = datetime(2014, 1, 23, 11, 0, tzinfo=timezone.utc)

        def fake_forecasts(observers, *_):
            return [
                [CloudHour(now, 80 if i == 0 else (0 if i == 1 else 70), 0, 0, CLEAR_VISIBILITY_M)]
                for i in range(len(observers))
            ]

        with (
            patch.object(site_scoring, "utc_now", return_value=now),
            patch.object(nearby, "iss_cache_path", return_value=ELEMENTS),
            patch.object(site_scoring, "fetch_cloud_forecasts", side_effect=fake_forecasts),
            patch.object(site_scoring, "artificial_skyglow", return_value=0.2),
        ):
            batch = site_scoring.score_candidates(home, ISS_DATE, points)

        self.assertEqual(batch.status, "ranked")
        self.assertEqual(batch.sites[0].id, "clear-park")
        self.assertEqual(batch.sites[0].status, "needs_verification")
        self.assertEqual(
            batch.sites[0].next_checks,
            ["event_time_access", "local_sightline", "observation_point", "parking"],
        )
        self.assertEqual(batch.sites[1].status, "below_gain_threshold")

    def test_discovery_disk_cache_and_builtin_city_history_and_enrich_endpoint(self):
        with TemporaryDirectory() as directory:
            overpass_calls = 0

            def fake_map_candidates(*_args, **_kwargs):
                nonlocal overpass_calls
                overpass_calls += 1
                return []

            with (
                patch.dict("os.environ", {"CALLISTO_DISCOVERY_CACHE": directory}),
                patch.object(discovery, "_map_candidates", side_effect=fake_map_candidates),
                patch.object(discovery, "_discovery_cache", {}),
            ):
                first = discovery.discover_shortlist(discovery.Point(51.4779, 0.0), use_cache=True)
                discovery._discovery_cache.clear()
                second = discovery.discover_shortlist(discovery.Point(51.4779, 0.0), use_cache=True)
            self.assertEqual(overpass_calls, 1)
            self.assertEqual(first, second)

        for city, planet, month in (
            ({"latitude": 51.4779, "longitude": 0.0, "timezone": "Europe/London"}, "Venus", 6),
            ({"latitude": 28.6139, "longitude": 77.209, "timezone": "Asia/Kolkata"}, "Venus", 6),
            ({"latitude": 1.3521, "longitude": 103.8198, "timezone": "Asia/Singapore"}, "Jupiter", 12),
            ({"latitude": -33.8688, "longitude": 151.2093, "timezone": "Australia/Sydney"}, "Venus", 12),
            ({"latitude": 40.7128, "longitude": -74.006, "timezone": "America/New_York"}, "Venus", 12),
            (PADUA, "Jupiter", 1),
        ):
            look_time = datetime(2026, month, 10, 20, 0, tzinfo=timezone.utc)
            event = ViewingEvent(
                target=planet,
                window_start=look_time,
                window_end=look_time + timedelta(hours=1),
                look_time=look_time,
                azimuth_deg=180.0,
                elevation_deg=35.0,
                cloud_status="available",
                cloud_factor=1.0,
                look_cloud_factor=1.0,
                observability=Observability(
                    score=80,
                    elevation_factor=0.7,
                    interval_cloud_factor=1.0,
                    moonlight_penalty=0.0,
                    moon_separation_deg=90.0,
                    transparency_factor=1.0,
                    skyglow_factor=0.9,
                    data_status="complete",
                ),
            )
            req = TonightRequest(**city, include_additional_planets=True, include_highlights=True)
            resp = TonightResponse(
                observing_date=look_time.date(),
                timezone=city["timezone"],
                iss_status="unavailable",
                iss_epoch=None,
                events=[event],
                highlights=[],
            )
            stories = planet_history.match_stories(req, resp)
            self.assertGreaterEqual(len(stories), 1, f"missing story for {city}")

        enrich_resp = self.client.post("/v1/highlights/enrich", json={
            "highlights": [{
                "planet": "Jupiter",
                "companion": "Moon",
                "look_time": PADUA_DATE.isoformat(),
                "azimuth_deg": 180.0,
                "elevation_deg": 40.0,
                "separation_deg": 2.0,
                "score": 8,
            }],
        })
        self.assertEqual(enrich_resp.status_code, 200)
        self.assertIn("highlights", enrich_resp.json())

    def test_overpass_mirror_fallback_stale_cache_and_iss_refresh_endpoint(self):
        seen_urls = []

        def fake_get_json(url, *_args, **_kwargs):
            seen_urls.append(url)
            if url == discovery._OVERPASS_MIRRORS[0]:
                raise discovery.DiscoveryUnavailable("504 timeout")
            return {"elements": []}

        with patch.object(discovery, "_get_json", side_effect=fake_get_json):
            mapped = discovery._query_overpass("[out:json];out;", discovery._OVERPASS_URL)
        self.assertEqual(mapped.elements, [])
        self.assertEqual(seen_urls, list(discovery._OVERPASS_MIRRORS[:2]))

        with TemporaryDirectory() as directory:
            origin = discovery.Point(51.4779, 0.0)
            disk_path = discovery._discovery_disk_path(origin, 10_000, 500, 30, 30, frozenset())
            with patch.dict("os.environ", {"CALLISTO_DISCOVERY_CACHE": directory}):
                disk_path = discovery._discovery_disk_path(origin, 10_000, 500, 30, 30, frozenset())
                discovery._disk_cache_write(disk_path, {"candidates": [{"id": "stale-ok"}]})
                stale_ts = (datetime.now(timezone.utc) - timedelta(days=10)).timestamp()
                os.utime(disk_path, (stale_ts, stale_ts))
                with (
                    patch.object(discovery, "_discovery_cache", {}),
                    patch.object(discovery, "_map_candidates", side_effect=discovery.DiscoveryUnavailable("all mirrors down")),
                ):
                    result = discovery.discover_shortlist(origin, use_cache=True)
            self.assertEqual(result["candidates"], [{"id": "stale-ok"}])

        with (
            patch.object(callisto_main, "iss_cache_path", return_value=ELEMENTS),
            patch.object(callisto_main, "refresh_iss_cache", return_value=True),
        ):
            refreshed = self.client.post("/v1/iss/refresh")
        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(refreshed.json()["refreshed"])
        self.assertEqual(refreshed.json()["iss_status"], "stale")
