import unittest
from datetime import date
from decimal import Decimal
from analytics.economics import model_economics, read_financial_metrics


class EconomicsTests(unittest.TestCase):
    def test_profit(self):
        r = model_economics(10, 2, "8", "15")
        self.assertEqual(r["estimated_contribution_rub"], Decimal("50"))
        self.assertEqual(r["estimated_margin_pct"], Decimal("62.5"))

    def test_unknown_cost(self):
        self.assertIsNone(model_economics(10, 2, 8, None)["estimated_contribution_rub"])

    def test_unknown_price(self):
        self.assertIsNone(model_economics(10, 2, None, 15)["estimated_contribution_rub"])

    def test_loss(self):
        self.assertEqual(model_economics(1, 1, 2, 5)["estimated_contribution_rub"], -3)

    def test_zero_value(self):
        self.assertIsNone(model_economics(0, 1, 8, 15)["estimated_margin_pct"])

    def test_invalid_rates(self):
        for value in ("NaN", "Infinity", -1):
            with self.assertRaises(ValueError):
                model_economics(10, 2, 8, value)

    def test_malformed_rates_raise_value_error(self):
        for value in ("not-a-number", "", True):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    model_economics(10, 2, value, 15)

    def test_invalid_counts(self):
        with self.assertRaises(ValueError):
            model_economics(-1, 2, 8, 15)

    def test_unknown_query(self):
        with self.assertRaises(ValueError):
            read_financial_metrics(None, "DROP TABLE", date(2026, 1, 1), date(2026, 1, 2))

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            read_financial_metrics(None, "revenue", date(2026, 1, 1), date(2026, 1, 1))
