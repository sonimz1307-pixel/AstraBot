"""Offline safety checks for the prepared YooKassa refund ledger migration."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql/004_yookassa_refunds.sql"


class YooKassaRefundLedgerMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = SQL.read_text(encoding="utf-8")

    def test_refund_identity_is_unique_per_shop(self):
        self.assertRegex(self.sql, r"UNIQUE\s*\(shop_id,\s*refund_id\)")

    def test_refund_is_linked_to_payment_and_has_valid_money_fields(self):
        for fragment in [
            "payment_id text NOT NULL",
            "amount numeric(18, 2) NOT NULL CHECK (amount > 0)",
            "currency text NOT NULL",
            "CHECK (currency ~ '^[A-Z]{3}$')",
            "shop_account text NOT NULL",
        ]:
            self.assertIn(fragment, self.sql)

    def test_upsert_is_idempotent_and_rejects_identity_conflicts(self):
        self.assertIn("ON CONFLICT ON CONSTRAINT yookassa_refunds_shop_refund_unique DO NOTHING", self.sql)
        self.assertIn("conflicting YooKassa refund identity or amount", self.sql)

    def test_completed_refund_cannot_be_downgraded(self):
        self.assertIn("WHEN existing.status = 'succeeded' THEN 'succeeded'", self.sql)
        self.assertIn("WHEN p_status = 'succeeded' THEN 'succeeded'", self.sql)
        self.assertIn("WHEN existing.status = 'canceled' THEN 'canceled'", self.sql)

    def test_public_and_user_roles_cannot_read_or_write_ledger(self):
        self.assertIn("ENABLE ROW LEVEL SECURITY", self.sql)
        self.assertIn("REVOKE ALL ON public.yookassa_refunds FROM PUBLIC, anon, authenticated", self.sql)
        self.assertIn("GRANT SELECT, INSERT, UPDATE ON public.yookassa_refunds TO service_role", self.sql)
        self.assertIn("TO service_role", self.sql)

    def test_refund_amount_cannot_exceed_original_payment(self):
        self.assertIn("payment_amount numeric(18, 2) NOT NULL", self.sql)
        self.assertIn("p_payment_amount numeric", self.sql)
        self.assertIn("p_amount < p_payment_amount", self.sql)
        self.assertIn("YooKassa refunds exceed original payment amount", self.sql)

    def test_concurrent_refunds_for_same_payment_are_serialized(self):
        self.assertIn("pg_advisory_xact_lock", self.sql)
        self.assertIn("hashtextextended(p_shop_id || ':' || p_payment_id, 0)", self.sql)
        self.assertIn("r.status = 'succeeded'", self.sql)

    def test_migration_is_transactional_and_not_applied_by_tests(self):
        self.assertRegex(self.sql, r"(?m)^BEGIN;")
        self.assertTrue(self.sql.rstrip().endswith("COMMIT;"))


if __name__ == "__main__":
    unittest.main()
