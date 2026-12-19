"""Offline safety checks for the persistent analytics query budget migration."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql/009_query_access_budget.sql"


class QueryAccessBudgetMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = SQL.read_text(encoding="utf-8")

    def test_migration_is_transactional(self):
        self.assertRegex(self.sql, r"(?m)^BEGIN;")
        self.assertTrue(self.sql.rstrip().endswith("COMMIT;"))

    def test_subject_fingerprint_is_fixed_length_and_not_raw_subject(self):
        self.assertIn("subject_fingerprint bytea NOT NULL CHECK (octet_length(subject_fingerprint) = 32)", self.sql)
        self.assertIn("HMAC-SHA256 the verified OAuth subject", self.sql)
        self.assertNotIn("subject text", self.sql.lower())

    def test_allowlists_metrics_and_validates_periods(self):
        self.assertIn("'clients', 'payments', 'free_usage'", self.sql)
        self.assertIn("p_end_date - p_start_date > 366", self.sql)
        self.assertIn("p_metric = 'clients'", self.sql)

    def test_serializes_concurrent_requests_for_each_subject(self):
        self.assertIn("pg_advisory_xact_lock", self.sql)
        self.assertIn("hashtextextended(encode(p_subject_fingerprint, 'hex'), 0)", self.sql)

    def test_rejects_overlapping_periods_and_repeated_snapshots(self):
        self.assertIn("daterange(q.start_date, q.end_date, '[)')", self.sql)
        self.assertIn("daterange(p_start_date, p_end_date, '[)')", self.sql)
        self.assertIn("q.start_date IS NOT NULL", self.sql)
        self.assertIn("(p_metric = 'clients' AND q.metric = 'clients')", self.sql)
        self.assertIn("p_metric <> 'clients'", self.sql)

    def test_applies_rolling_query_limit_and_retention(self):
        self.assertIn("v_recent_count >= 20", self.sql)
        self.assertIn("interval '24 hours'", self.sql)
        self.assertIn("interval '30 days'", self.sql)

    def test_public_cannot_read_or_execute_budget_objects(self):
        self.assertIn("REVOKE ALL ON nabex_analytics.query_access_budget FROM PUBLIC", self.sql)
        self.assertIn("REVOKE ALL ON FUNCTION nabex_analytics.consume_query_budget(bytea, text, date, date)", self.sql)
        self.assertIn("GRANT EXECUTE ON FUNCTION", self.sql)
        self.assertIn("TO nabex_analytics_mcp", self.sql)
        self.assertIn("GRANT SELECT ON", self.sql)

    def test_function_is_security_definer_with_fixed_search_path(self):
        self.assertRegex(self.sql, r"SECURITY DEFINER\s+SET search_path = pg_catalog, nabex_analytics")


if __name__ == "__main__":
    unittest.main()
