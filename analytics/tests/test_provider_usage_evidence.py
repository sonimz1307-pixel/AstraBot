import pathlib
import unittest
from decimal import Decimal
from unittest.mock import Mock

from analytics.provider_evidence_store import persist_generation_usage_evidence


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ProviderGenerationUsageStoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)

    def test_persists_native_units_through_guarded_database_function(self):
        result = persist_generation_usage_evidence(
            self.conn,
            provider="kie",
            model="veo3_lite",
            provider_task_id="kie-task-123",
            usage_quantity=35,
            usage_unit="kie_credit",
            resolution="1080p",
            observed_at="2026-12-09T08:05:00Z",
            source="kie_jobs_recordInfo",
        )
        self.assertTrue(result["inserted"])
        self.assertEqual(result["usage_evidence"]["usage_quantity"], Decimal("35"))
        sql, params = self.conn.execute.call_args.args
        self.assertIn("persist_provider_generation_usage_evidence", sql)
        self.assertEqual(params[0:5], ("kie", "veo3_lite", "kie-task-123", Decimal("35"), "kie_credit"))

    def test_rejects_nonfinite_negative_or_boolean_quantity_before_write(self):
        for value in (-1, True, "NaN", "Infinity"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                persist_generation_usage_evidence(
                    self.conn, provider="kie", model="veo3_lite",
                    provider_task_id="kie-task-123", usage_quantity=value,
                    usage_unit="kie_credit", observed_at="2026-12-09T08:05:00Z",
                    source="kie_jobs_recordInfo",
                )
        self.conn.execute.assert_not_called()


class ProviderGenerationUsageMigrationTests(unittest.TestCase):
    def test_migration_is_append_only_and_exposes_only_aggregate_view(self):
        sql = (ROOT / "sql" / "014_provider_generation_usage_evidence.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS nabex_analytics.provider_generation_usage_evidence", sql)
        self.assertIn("FOREIGN KEY (provider, provider_task_id)", sql)
        self.assertIn("REFERENCES nabex_analytics.provider_generation_evidence", sql)
        self.assertIn("reject_evidence_mutation()", sql)
        self.assertIn("CREATE OR REPLACE FUNCTION nabex_analytics.persist_provider_generation_usage_evidence", sql)
        self.assertIn("CREATE OR REPLACE VIEW nabex_analytics.daily_provider_usage", sql)
        self.assertIn("count(*) AS task_count", sql)
        self.assertIn("sum(usage_quantity) AS total_usage", sql)
        self.assertIn("count(DISTINCT customer_key) AS distinct_customers", sql)
        self.assertIn("REVOKE ALL ON nabex_analytics.provider_generation_usage_evidence", sql)
        self.assertIn("nabex_analytics.daily_provider_usage FROM PUBLIC", sql)
        self.assertIn("query_access_budget_metric_check", sql)
        self.assertIn("'provider_usage'", sql)
        self.assertIn("GRANT SELECT ON nabex_analytics.daily_provider_usage TO nabex_analytics_mcp", sql)
        self.assertIn("GRANT EXECUTE ON FUNCTION nabex_analytics.persist_provider_generation_usage_evidence", sql)
        self.assertNotIn("prompt", sql.lower())
        self.assertNotIn("image_url", sql.lower())
        self.assertNotIn("audio_url", sql.lower())
        self.assertNotIn("video_url", sql.lower())




class ProviderUsageCostEstimateMigrationTests(unittest.TestCase):
    def test_list_rate_is_explicit_usd_estimate_not_booked_cost(self):
        sql = (ROOT / "sql" / "016_provider_usage_list_rate_estimate.sql").read_text(encoding="utf-8")
        self.assertIn("daily_provider_usage_cost_estimate", sql)
        self.assertIn("usage.provider = 'kie'", sql)
        self.assertIn("usage.usage_unit = 'kie_credit'", sql)
        self.assertIn("usage.total_usage * 0.005", sql)
        self.assertIn("estimated_cost_usd_list_rate", sql)
        self.assertIn("list_rate_usd_per_credit", sql)
        self.assertIn("list_rate_snapshot_date", sql)
        self.assertIn("DATE '2026-12-12'", sql)
        self.assertIn("not a provider invoice", sql.lower())
        self.assertIn("top-up bonuses", sql.lower())
        self.assertIn("GRANT SELECT ON nabex_analytics.daily_provider_usage_cost_estimate TO nabex_analytics_mcp", sql)
        self.assertNotIn("UPDATE ", sql.upper())
        self.assertNotIn("DELETE ", sql.upper())


if __name__ == "__main__":
    unittest.main()
