import math
import unittest

from .engine import Factor, band_for_score, compute_risk_score


class ScoringEngineTests(unittest.TestCase):
    def test_four_band_boundaries_are_inclusive_at_each_threshold(self):
        self.assertEqual(band_for_score(34.99), 'low')
        self.assertEqual(band_for_score(35), 'watch')
        self.assertEqual(band_for_score(55), 'elevated')
        self.assertEqual(band_for_score(75), 'high')

    def test_custom_thresholds_and_invalid_thresholds(self):
        self.assertEqual(
            band_for_score(50, low_threshold=20, medium_threshold=40, high_threshold=60),
            'elevated',
        )
        with self.assertRaises(ValueError):
            band_for_score(50, low_threshold=40, medium_threshold=40, high_threshold=60)

    def test_non_finite_scores_and_factor_values_are_rejected(self):
        with self.assertRaises(ValueError):
            band_for_score(math.inf)
        with self.assertRaises(ValueError):
            compute_risk_score([Factor('attendance', 0.5, math.nan)])

    def test_factor_contributions_are_ranked_highest_first(self):
        score, ranked = compute_risk_score([
            Factor('attendance', 0.5, 5),
            Factor('assessment', 0.5, 8),
        ])

        self.assertEqual(score, 13)
        self.assertEqual([factor['name'] for factor in ranked], ['assessment', 'attendance'])
