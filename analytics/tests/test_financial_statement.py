import unittest
from decimal import Decimal
from analytics.financial_statement import statement


class StatementTests(unittest.TestCase):
    def base(self, **changes):
        values = dict(receipts=1000, cash_refunds=100, payment_fees=30,
                      provider_costs=300, operating_expenses=100, taxes=70)
        values.update(changes)
        return statement(**values)

    def test_complete(self):
        result = self.base()
        self.assertEqual(result["net_receipts"], 900)
        self.assertEqual(result["cash_surplus_after_tax"], 400)
        self.assertEqual(result["cash_margin_pct"], Decimal(400) / 900 * 100)

    def test_missing(self):
        result = self.base(provider_costs=None)
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(result["missing"], ["provider_costs"])

    def test_each_missing_input_prevents_profit(self):
        for field in ("receipts", "cash_refunds", "payment_fees",
                      "provider_costs", "operating_expenses", "taxes"):
            with self.subTest(field=field):
                result = self.base(**{field: None})
                self.assertIsNone(result["cash_surplus_after_tax"])
                self.assertIn(field, result["missing"])

    def test_loss(self):
        self.assertEqual(self.base(provider_costs=1000)["cash_surplus_after_tax"], -300)

    def test_zero_net(self):
        self.assertIsNone(self.base(cash_refunds=1000)["cash_margin_pct"])

    def test_invalid(self):
        for value in ("NaN", "Infinity", -1, "bad", True, False):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.base(payment_fees=value)

    def test_decimal_inputs(self):
        result = statement(receipts="10.50", cash_refunds="0", payment_fees="0",
                           provider_costs="2.25", operating_expenses="1", taxes="0")
        self.assertEqual(result["cash_surplus_after_tax"], Decimal("7.25"))
