from __future__ import annotations

import unittest

from kling45_pricing import (
    KLING45_TOKENS_PER_SEC,
    calculate_kling45_price,
    normalize_kling45_price_duration,
    normalize_kling45_price_resolution,
)


class Kling45PricingTests(unittest.TestCase):
    def test_rates_match_resolution_tiers(self):
        self.assertEqual(KLING45_TOKENS_PER_SEC, {"480p": 1, "1080p": 4})

    def test_price_is_per_second(self):
        self.assertEqual(calculate_kling45_price("480p", 3), 3)
        self.assertEqual(calculate_kling45_price("480p", 45), 45)
        self.assertEqual(calculate_kling45_price("1080p", 3), 12)
        self.assertEqual(calculate_kling45_price("1080p", 45), 180)

    def test_resolution_and_duration_are_strict(self):
        self.assertEqual(normalize_kling45_price_resolution("1080p"), "1080p")
        self.assertEqual(normalize_kling45_price_duration(45), 45)
        with self.assertRaises(ValueError):
            normalize_kling45_price_resolution("4k")
        with self.assertRaises(ValueError):
            normalize_kling45_price_duration(46)
        with self.assertRaises(ValueError):
            normalize_kling45_price_duration(2)


if __name__ == "__main__":
    unittest.main()
