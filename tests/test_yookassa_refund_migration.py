import unittest
from pathlib import Path


class YooKassaRefundMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.sql = (root / "analytics/sql/004_yookassa_refunds.sql").read_text(encoding="utf-8")

    def test_refund_identity_is_unique_per_shop(self):
        self.assertIn("UNIQUE (shop_id, refund_id)", self.sql)
        self.assertIn("yookassa_refunds_shop_refund_unique", self.sql)

    def test_upsert_rejects_changed_financial_identity(self):
        self.assertIn("existing.payment_id <> p_payment_id", self.sql)
        self.assertIn("existing.amount <> p_amount", self.sql)
        self.assertIn("existing.currency <> p_currency", self.sql)
        self.assertIn("conflicting YooKassa refund identity or amount", self.sql)

    def test_upsert_does_not_downgrade_succeeded_refund(self):
        self.assertIn("WHEN existing.status = 'succeeded' THEN 'succeeded'", self.sql)
        self.assertIn("WHEN p_status = 'succeeded' THEN 'succeeded'", self.sql)

    def test_refund_rpc_is_not_available_to_public_client_roles(self):
        self.assertIn("FROM PUBLIC, anon, authenticated", self.sql)
        self.assertIn("TO service_role", self.sql)

    def test_refund_ledger_does_not_mutate_token_balance(self):
        self.assertNotIn("credit_tokens", self.sql.lower())
        self.assertNotIn("token_balance", self.sql.lower())


if __name__ == "__main__":
    unittest.main()
