import unittest
from decimal import Decimal
from analytics.financial_statement import statement

class StatementTests(unittest.TestCase):
    def base(self, **changes):
        values=dict(receipts=1000,cash_refunds=100,payment_fees=30,
                    provider_costs=300,operating_expenses=100,taxes=70)
        values.update(changes)
        return statement(**values)
    def test_complete(self):
        r=self.base()
        self.assertEqual(r["net_receipts"],900)
        self.assertEqual(r["cash_surplus_after_tax"],400)
        self.assertEqual(r["cash_margin_pct"],Decimal(400)/900*100)
    def test_missing(self):
        r=self.base(provider_costs=None)
        self.assertIsNone(r["cash_surplus_after_tax"])
        self.assertEqual(r["missing"],["provider_costs"])
    def test_loss(self):
        self.assertEqual(self.base(provider_costs=1000)["cash_surplus_after_tax"],-300)
    def test_zero_net(self):
        self.assertIsNone(self.base(cash_refunds=1000)["cash_margin_pct"])
    def test_invalid(self):
        for v in ("NaN","Infinity",-1,"bad"):
            with self.assertRaises(ValueError):
                self.base(payment_fees=v)

    def test_decimal_inputs(self):
        r=statement(receipts="10.50",cash_refunds="0",payment_fees="0",
                    provider_costs="2.25",operating_expenses="1",taxes="0")
        self.assertEqual(r["cash_surplus_after_tax"],Decimal("7.25"))
