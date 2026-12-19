import unittest
from datetime import date, datetime
from decimal import Decimal
from analytics.fx import convert_to_rub, sum_provider_costs_rub

class CurrencyConversionTests(unittest.TestCase):
    def convert(self, **changes):
        values = dict(amount="12.34", currency="USD", rate_to_rub="90.125",
                      rate_date=date(2026, 12, 5), rate_source="provider invoice FX rate")
        values.update(changes)
        return convert_to_rub(**values)

    def entry(self, entry_id="kie-1", **changes):
        values = dict(entry_id=entry_id, amount="2.50", currency="USD",
                      rate_to_rub="90", rate_date=date(2026, 12, 5), rate_source="invoice")
        values.update(changes)
        return values

    def test_converts_using_explicit_rate_and_provenance(self):
        result = self.convert()
        self.assertEqual(result["amount_rub"], Decimal("1112.14"))
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["rate_date"], date(2026, 12, 5))
        self.assertEqual(result["rate_source"], "provider invoice FX rate")

    def test_rub_requires_identity_exchange_rate(self):
        self.assertEqual(self.convert(currency="RUB", rate_to_rub="1")["amount_rub"], Decimal("12.34"))
        for rate in ("0.99", "1.01", "90"):
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, "identity exchange rate"):
                self.convert(currency="RUB", rate_to_rub=rate)

    def test_rounds_half_up_to_kopecks(self):
        self.assertEqual(self.convert(amount="1", rate_to_rub="1.005")["amount_rub"], Decimal("1.01"))

    def test_zero_amount_is_valid(self):
        self.assertEqual(self.convert(amount="0")["amount_rub"], Decimal("0.00"))

    def test_rejects_missing_or_invalid_provenance(self):
        for changes in ({"rate_date": None}, {"rate_date": datetime(2026, 12, 5)},
                        {"rate_source": ""}, {"rate_source": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.convert(**changes)

    def test_rejects_invalid_currency(self):
        for currency in ("usd", "US", "USDT", "", None):
            with self.subTest(currency=currency), self.assertRaises(ValueError):
                self.convert(currency=currency)

    def test_rejects_invalid_amount_or_rate(self):
        for changes in ({"amount": True}, {"amount": "-1"}, {"amount": "NaN"},
                        {"amount": "Infinity"}, {"amount": "bad"}, {"rate_to_rub": True},
                        {"rate_to_rub": "0"}, {"rate_to_rub": "-1"}, {"rate_to_rub": "NaN"},
                        {"rate_to_rub": "Infinity"}, {"rate_to_rub": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.convert(**changes)

    def test_sums_multiple_provider_costs_in_rub(self):
        result = sum_provider_costs_rub([self.entry("kie-1", amount="2.50"),
            self.entry("suno-1", amount="1.25", currency="EUR", rate_to_rub="100")])
        self.assertEqual(result["total_rub"], Decimal("350.00"))
        self.assertEqual(result["converted_count"], 2)

    def test_missing_rate_makes_total_unavailable(self):
        result = sum_provider_costs_rub([self.entry("kie-1"), self.entry("suno-1", rate_to_rub=None)])
        self.assertIsNone(result["total_rub"])
        self.assertEqual(result["missing_entry_ids"], ["suno-1"])
        self.assertEqual(result["converted_count"], 1)

    def test_empty_entries_are_verified_zero(self):
        result = sum_provider_costs_rub([])
        self.assertEqual(result["total_rub"], Decimal("0.00"))
        self.assertEqual(result["entry_count"], 0)

    def test_duplicate_entries_are_rejected(self):
        with self.assertRaises(ValueError):
            sum_provider_costs_rub([self.entry("same"), self.entry("same")])

    def test_groups_costs_by_provider_and_model(self):
        from analytics.fx import group_provider_costs_rub
        entries = [
            {**self.entry("kie-1", amount="2"), "provider": "KIE", "model": "Seedance"},
            {**self.entry("kie-2", amount="1"), "provider": "kie", "model": "Seedance"},
            {**self.entry("suno-1", amount="3"), "provider": "Suno", "model": "Suno v5"},
        ]
        result = group_provider_costs_rub(entries)
        self.assertEqual(result["total_rub"], Decimal("540.00"))
        self.assertEqual(len(result["groups"]), 2)
        kie = next(row for row in result["groups"] if row["provider"] == "kie")
        self.assertEqual(kie["entry_count"], 2)
        self.assertEqual(kie["total_rub"], Decimal("270.00"))

    def test_model_group_total_is_unknown_when_one_entry_lacks_fx(self):
        from analytics.fx import group_provider_costs_rub
        entries = [
            {**self.entry("kie-1"), "provider": "kie", "model": "Seedance"},
            {**self.entry("kie-2", rate_to_rub=None), "provider": "kie", "model": "Seedance"},
        ]
        result = group_provider_costs_rub(entries)
        self.assertIsNone(result["total_rub"])
        self.assertIsNone(result["groups"][0]["total_rub"])
        self.assertEqual(result["groups"][0]["missing_entry_ids"], ["kie-2"])

    def test_invalid_entry_is_rejected(self):
        for entries in ("not-list", [None], [{}], [self.entry(amount=True)]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                sum_provider_costs_rub(entries)

if __name__ == "__main__":
    unittest.main()