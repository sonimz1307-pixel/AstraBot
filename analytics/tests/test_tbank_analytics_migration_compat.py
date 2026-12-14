"""Regression tests for T-Bank token-credit coverage in analytics views."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TBankAnalyticsMigrationCompatibilityTests(unittest.TestCase):
    def test_base_payment_views_include_tbank_and_legacy_yookassa_reasons(self):
        for relative_path in (
            "sql/001_read_only_views.sql",
            "sql/002_financial_views.sql",
            "sql/003_reconciliation.sql",
        ):
            with self.subTest(migration=relative_path):
                sql = (ROOT / relative_path).read_text(encoding="utf-8")
                self.assertIn("'tbank_topup'", sql)
                self.assertIn("'tbank_subscription'", sql)
                self.assertIn("'yookassa_topup'", sql)
                self.assertIn("'yookassa_subscription'", sql)


if __name__ == "__main__":
    unittest.main()
