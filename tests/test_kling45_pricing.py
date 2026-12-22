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

    def test_retail_rates_keep_margin_at_non_promotional_reference_prices(self):
        # Snapshot economics: 9 RUB face value/token and CBR 2026-12-19 USD/RUB.
        fx_rub_per_usd = 83.4458
        official_usd_per_sec = {"480p": 0.049, "1080p": 0.197}
        for resolution, rate in KLING45_TOKENS_PER_SEC.items():
            retail_rub_per_sec = rate * 9.0
            provider_rub_per_sec = official_usd_per_sec[resolution] * fx_rub_per_usd
            gross_margin = (retail_rub_per_sec - provider_rub_per_sec) / retail_rub_per_sec
            self.assertGreaterEqual(gross_margin, 0.54, resolution)

    def test_resolution_and_duration_are_strict(self):
        self.assertEqual(normalize_kling45_price_resolution("1080p"), "1080p")
        self.assertEqual(normalize_kling45_price_duration(45), 45)
        with self.assertRaises(ValueError):
            normalize_kling45_price_resolution("4k")
        with self.assertRaises(ValueError):
            normalize_kling45_price_duration(46)
        with self.assertRaises(ValueError):
            normalize_kling45_price_duration(2)
        for invalid in (5.5, "5.5", float("nan"), float("inf")):
            with self.subTest(duration=invalid):
                with self.assertRaises(ValueError):
                    normalize_kling45_price_duration(invalid)


if __name__ == "__main__":
    unittest.main()
