import unittest
from app.services.partner_token_preview import preview


class TokenPreview(unittest.TestCase):
    def setUp(self):
        self.p = dict(id=1, verified=True, earned_kop=100, paid_kop=0,
                      pending_kop=0, available_kop=100)
        self.r = dict(partner_id=1, buyer_id=2, verified=True, provider="bank",
                      payment_id="a", net_paid_tokens=109, net_commission_kop=100,
                      allocated_paid_kop=0)
        self.s = dict(complete=True, partners=[self.p], commissions=[self.r])

    def result(self):
        return preview(self.s)[0]

    def test_fraction(self):
        self.assertEqual(self.result()["remainder"], "9/10")
        self.s["commissions"].append(dict(self.r, payment_id="b", net_paid_tokens=1))
        self.p.update(earned_kop=200, available_kop=200)
        self.assertEqual(self.result()["whole_tokens"], 11)

    def test_payouts(self):
        for paid, expected in [(50, 5), (100, 0)]:
            self.p.update(paid_kop=paid, available_kop=100-paid)
            self.r.update(allocated_paid_kop=paid)
            self.assertEqual(self.result()["whole_tokens"], expected)

    def test_hold(self):
        self.p.update(pending_kop=100, available_kop=0)
        self.assertIsNone(self.result()["whole_tokens"])

    def test_invalid(self):
        for change in [dict(buyer_id=1), dict(verified=False), dict(net_paid_tokens=None),
                       dict(net_paid_tokens=True), dict(net_commission_kop=80)]:
            self.s["commissions"] = [dict(self.r, **change)]
            self.assertIsNone(self.result()["whole_tokens"])

    def test_cross_partner_duplicate(self):
        self.s["partners"].append(dict(self.p, id=3))
        self.s["commissions"].append(dict(self.r, partner_id=3))
        self.assertTrue(all("duplicate_payment" in x["issues"] for x in preview(self.s)))

    def test_reversed(self):
        self.p.update(earned_kop=0, available_kop=0)
        self.r.update(net_paid_tokens=0, net_commission_kop=0)
        self.assertEqual(self.result()["whole_tokens"], 0)

    def test_missing_page(self):
        self.s["complete"] = False
        with self.assertRaises(ValueError):
            preview(self.s)
