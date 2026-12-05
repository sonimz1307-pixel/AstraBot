import unittest
from datetime import date, datetime
from decimal import Decimal
from analytics.fx import convert_to_rub


class CurrencyConversionTests(unittest.TestCase):
    def convert(self, **changes):
        values = dict(
            amount="12.34", currency="USD", rate_to_rub="90.125",
            rate_date=date(2026, 12, 5), rate_source="provider invoice FX rate",
        )
        values.update(changes)
        return convert_to_rub(**values)

    def test_converts_using_explicit_rate_and_provenance(self):
        result = self.convert()
        self.assertEqual(result["amount_rub"], Decimal("1111.14"))
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["rate_date"], date(2026, 12, 5))
        self.assertEqual(result["rate_source"], "provider invoice FX rate")

    def test_rounds_half_up_to_kopecks(self):
        result = self.convert(amount="1", rate_to_rub="1.005")
        self.assertEqual(result["amount_rub"], Decimal("1.01"))

    def test_zero_amount_is_valid(self):
        self.assertEqual(self.convert(amount="0")["amount_rub"], Decimal("0.00"))

    def test_rejects_missing_or_invalid_provenance(self):
        for changes in (
            {"rate_date": None}, {"rate_date": datetime(2026, 12, 5)},
            {"rate_source": ""}, {"rate_source": None},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.convert(**changes)

    def test_rejects_invalid_currency(self):
        for currency in ("usd", "US", "USDT", "", None):
            with self.subTest(currency=currency):
                with self.assertRaises(ValueError):
                    self.convert(currency=currency)

    def test_rejects_invalid_amount_or_rate(self):
        for changes in (
            {"amount": True}, {"amount": "-1"}, {"amount": "NaN"},
            {"amount": "Infinity"}, {"amount": "bad"},
            {"rate_to_rub": True}, {"rate_to_rub": "0"},
            {"rate_to_rub": "-1"}, {"rate_to_rub": "NaN"},
            {"rate_to_rub": "Infinity"}, {"rate_to_rub": "bad"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.convert(**changes)


if __name__ == "__main__":
    unittest.main()
