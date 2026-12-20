from pathlib import Path
import unittest

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_period_audit_20261128.sql").read_text()


class PartnerPeriodAudit(unittest.TestCase):
    def test_explicit_inclusive_cutoff(self):
        self.assertIn("created_at >= TIMESTAMPTZ '2026-11-28 00:00:00+00'", SQL)

    def test_read_only_transaction(self):
        self.assertIn("BEGIN READ ONLY;", SQL)
        self.assertTrue(SQL.rstrip().endswith("ROLLBACK;"))

    def test_never_writes_or_credits(self):
        forbidden = ("INSERT INTO", "UPDATE ", "DELETE FROM", "nabex_balance_change(",
                     "partner_rewards_private.credit(")
        upper = SQL.upper()
        for token in forbidden:
            self.assertNotIn(token.upper(), upper)

    def test_keeps_lifetime_balance_and_ledger_checks(self):
        self.assertIn("Lifetime balances", SQL)
        self.assertIn("reason='partner_token_reward'", SQL)
        self.assertIn("COUNT(DISTINCT ref_id)", SQL)
        self.assertIn("HAVING COUNT(*) > 1 OR ref_id IS NULL", SQL)
