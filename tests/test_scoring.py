import unittest

from callisto.astronomy.orbit import SatellitePosition
from callisto.conditions.scoring import lunar_glare, score_window

HIGH_ELEVATION = 90
LOW_ELEVATION = 30
MAX_SCORE = 100
QUARTER_TURN = 90
HALF_TURN = 180
FULL_TURN = 360
WRAP_OFFSET = 1
FULL_MOON_PENALTY = 0.25
CLOUD_FACTORS = (1, 0.5, 0)


class ScoringTests(unittest.TestCase):
    def test_thicker_cloud_reduces_the_score_and_overcast_is_zero(self):
        scores = [score_window(HIGH_ELEVATION, cloud, 0, 0).score for cloud in CLOUD_FACTORS]
        self.assertEqual(scores, [MAX_SCORE, MAX_SCORE // 2, 0])

    def test_missing_cloud_has_no_numeric_score(self):
        self.assertIsNone(score_window(HIGH_ELEVATION, None, 0, 0).score)

    def test_moon_at_or_below_horizon_has_no_glare(self):
        for altitude in (0, -LOW_ELEVATION):
            self.assertEqual(lunar_glare(altitude, 1, 0), 0)

    def test_higher_moon_and_greater_illumination_increase_glare(self):
        self.assertGreater(lunar_glare(HIGH_ELEVATION, 1, 0), lunar_glare(LOW_ELEVATION, 1, 0))
        self.assertGreater(lunar_glare(HIGH_ELEVATION, 1, 0), lunar_glare(HIGH_ELEVATION, 0.5, 0))

    def test_moonlight_penalty_decreases_as_target_moves_away_from_moon(self):
        nearby, halfway, opposite = [
            lunar_glare(HIGH_ELEVATION, 1, angle) for angle in (0, QUARTER_TURN, HALF_TURN)
        ]
        self.assertEqual(nearby, FULL_MOON_PENALTY)
        self.assertGreater(nearby, halfway)
        self.assertGreater(halfway, opposite)
        self.assertGreater(opposite, 0)
        self.assertEqual(lunar_glare(HIGH_ELEVATION, 0, 0), 0)

    def test_separation_wraps_north_and_accounts_for_elevation(self):
        west = SatellitePosition(FULL_TURN - WRAP_OFFSET, 0)
        east = SatellitePosition(WRAP_OFFSET, 0)
        self.assertAlmostEqual(west.separation_deg(east), 2 * WRAP_OFFSET)
        self.assertAlmostEqual(west.separation_deg(SatellitePosition(west.azimuth_deg, LOW_ELEVATION)),
                               LOW_ELEVATION)

    def test_separation_handles_coincident_zenith_and_antipodes(self):
        zenith = SatellitePosition(0, HIGH_ELEVATION)
        self.assertAlmostEqual(zenith.separation_deg(SatellitePosition(HALF_TURN, HIGH_ELEVATION)), 0)
        horizon = SatellitePosition(0, 0)
        self.assertAlmostEqual(horizon.separation_deg(SatellitePosition(HALF_TURN, 0)), HALF_TURN)

    def test_lower_target_elevation_reduces_the_score(self):
        self.assertLess(score_window(LOW_ELEVATION, 1, 0, 0).score,
                        score_window(HIGH_ELEVATION, 1, 0, 0).score)

    def test_haze_and_skyglow_reduce_the_score_and_missing_inputs_are_explicit(self):
        clear = score_window(HIGH_ELEVATION, 1, 0, 0, visibility_m=30_000, skyglow_mcd_m2=0)
        hazy = score_window(HIGH_ELEVATION, 1, 0, 0, visibility_m=500, skyglow_mcd_m2=0)
        city = score_window(HIGH_ELEVATION, 1, 0, 0, visibility_m=30_000, skyglow_mcd_m2=5)
        partial = score_window(HIGH_ELEVATION, 1, 0, 0)
        self.assertLess(hazy.score, clear.score)
        self.assertLess(city.score, clear.score)
        self.assertEqual(partial.data_status, "partial")
        self.assertIsNone(partial.transparency_factor)
        self.assertIsNone(partial.skyglow_factor)

    def test_surface_visibility_and_cloud_do_not_apply_two_weather_penalties(self):
        result = score_window(HIGH_ELEVATION, 0.5, 0, 0, visibility_m=10_000, skyglow_mcd_m2=0)
        self.assertEqual(result.score, MAX_SCORE // 2)
