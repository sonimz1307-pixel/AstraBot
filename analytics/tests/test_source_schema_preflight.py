import unittest
from pathlib import Path


class SourceSchemaPreflightTests(unittest.TestCase):
    def test_preflight_covers_tables_used_by_read_only_cash_and_token_adapters(self):
        sql = (Path(__file__).resolve().parents[1] / "source_schema_preflight.sql").read_text()
        required = (
            "('bot_balance_ledger', 'id', 'row_id')",
            "('bot_balance_ledger', 'meta', 'json')",
            "('bot_user_balance', 'telegram_user_id', 'integer')",
            "('bot_user_balance', 'balance_tokens', 'integer')",
            "('yookassa_payment_intents', 'payment_type', 'text')",
            "('yookassa_payment_intents', 'tokens', 'integer')",
            "('yookassa_refunds', 'payment_id', 'text')",
            "('yookassa_refunds', 'status', 'text')",
            "('nabex_tbank_orders', 'id', 'row_id')",
            "('nabex_tbank_orders', 'amount_kopecks', 'integer')",
            "('nabex_tbank_orders', 'bank_payment_id', 'text')",
        )
        for fragment in required:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, sql)

    def test_preflight_is_catalog_only_and_does_not_read_customer_rows(self):
        sql = (Path(__file__).resolve().parents[1] / "source_schema_preflight.sql").read_text().lower()
        self.assertIn("pg_catalog.pg_namespace", sql)
        self.assertIn("pg_catalog.pg_attribute", sql)
        self.assertNotIn("insert into", sql)
        self.assertNotIn("update ", sql)
        self.assertNotIn("delete from", sql)
        self.assertNotIn("public.bot_balance_ledger", sql)


if __name__ == "__main__":
    unittest.main()
