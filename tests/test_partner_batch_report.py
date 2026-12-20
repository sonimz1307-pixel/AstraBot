from pathlib import Path
import unittest
from scripts.partner_batch_report import batch


class Batch(unittest.TestCase):
    def setUp(self):
        partner = dict(partner_id=1, expected_rows=2, commission_count=1, unmatched=0,
                       orders_without_commission=0, next_check="check_refunds_and_bonuses",
                       pending_payout_balance_rub=0, available_balance_rub=10, paid_total_rub=0)
        purchase = dict(commission_id="183bf015-9505-49cf-ada0-cb392f42909f", partner_id=1,
                        provider="tbank", payment_id="tb-123", buyer_id=3)
        profile = dict(id=1, verified=True, available_kop=1000, pending_kop=0, paid_kop=0, earned_kop=1000)
        self.data = dict(snapshot_id="batch", commission_count=1,
                         partners=[partner,dict(partner,partner_id=2,commission_count=0,available_balance_rub=0)],
                         commissions=[dict(purchase,purchased_tokens=115,commission_rub=10)])
        self.evidence = dict(snapshot_id="batch", complete=True,
                             partners=[profile,dict(profile,id=2,available_kop=0,earned_kop=0)],
                             commissions=[dict(purchase,verified=True,net_commission_kop=1000,
                                               allocated_paid_kop=0,net_paid_tokens=105,bonus_tokens=10)])

    def test_preflight_consistent(self):
        self.assertIn(Path("scripts/partner_token_preflight.sql").read_text().strip().rstrip(";"),
                      Path("scripts/partner_batch_export.sql").read_text())

    def test_missing_proof(self):
        report = batch(self.data)
        self.assertEqual(report["review"], 2)
        self.assertTrue(all(r["whole_tokens"] is None for r in report["rows"]))

    def test_totals(self):
        report = batch(self.data,self.evidence)
        self.assertEqual((report["review"],report["subtotal_whole_tokens"]), (0,10))
        self.assertEqual(report["rows"][0]["remainder"], "1/2")
        self.assertEqual(report["rows"][1]["whole_tokens"],0)

    def test_invalid_export(self):
        self.data["partners"].pop()
        with self.assertRaises(ValueError):
            batch(self.data)

    def test_stale(self):
        self.evidence["snapshot_id"]="older"
        with self.assertRaises(ValueError):
            batch(self.data,self.evidence)

    def test_changes(self):
        original = self.data["commissions"][0]
        for field in ("payment_id","buyer_id","purchased_tokens","commission_rub"):
            self.data["commissions"][0]=dict(original, **{field: 42})
            report=batch(self.data,self.evidence)
            self.assertEqual(report["review"],1)
            self.assertIsNone(report["rows"][0]["whole_tokens"])

    def test_pending(self):
        self.data["partners"][0]["pending_payout_balance_rub"]=1
        self.assertIsNone(batch(self.data,self.evidence)["rows"][0]["whole_tokens"])
