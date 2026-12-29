"""Offline safety tests for the read-only PostgreSQL privilege audit."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "sql/010_privilege_audit.sql"


class PrivilegeAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = SQL.read_text(encoding="utf-8")

    def test_audit_contains_only_read_queries(self):
        # Strip comments and quoted literals before checking for mutating SQL.
        source = re.sub(r"--[^\n]*", "", self.sql)
        source = re.sub(r"'(?:''|[^'])*'", "''", source)
        self.assertIsNone(re.search(
            r"\b(CREATE|ALTER|DROP|TRUNCATE|INSERT|UPDATE|DELETE|GRANT|REVOKE)\b",
            source, re.IGNORECASE,
        ))
        self.assertGreaterEqual(len(re.findall(r"\bSELECT\b", source, re.IGNORECASE)), 5)

    def test_checks_missing_and_privileged_mcp_role(self):
        self.assertIn("MISSING_MCP_ROLE", self.sql)
        self.assertIn("MCP_ROLE_PRIVILEGED", self.sql)
        self.assertIn("MCP_ROLE_MISSING_LOGIN", self.sql)
        self.assertIn("MCP_INHERITS_ROLE", self.sql)

    def test_checks_view_owners_and_source_table_ownership(self):
        self.assertIn("MISSING_OR_UNSAFE_VIEW", self.sql)
        self.assertIn("VIEW_OWNER_OWNS_SOURCE_TABLE", self.sql)
        self.assertIn("PUBLIC_CAN_READ_AGGREGATE_VIEW", self.sql)

    def test_checks_raw_table_and_schema_privileges(self):
        self.assertIn("MCP_HAS_RAW_TABLE_PRIVILEGE", self.sql)
        self.assertIn("MCP_HAS_SCHEMA_CREATE", self.sql)

    def test_missing_role_does_not_break_second_result_set(self):
        self.assertIn("LEFT JOIN pg_roles r ON r.rolname='nabex_analytics_mcp'", self.sql)
        self.assertIn("CASE WHEN r.oid IS NULL THEN false", self.sql)

    def test_checks_inherited_privileges_of_view_and_function_owners(self):
        self.assertIn("VIEW_OWNER_INHERITS_ROLE", self.sql)
        self.assertIn("SECURITY_DEFINER_FUNCTION_OWNER_INHERITS_ROLE", self.sql)
        self.assertIn("SECURITY_DEFINER_FUNCTION_OWNER_OWNS_SOURCE_TABLE", self.sql)

    def test_reports_expected_view_select_permissions(self):
        self.assertIn("mcp_can_select", self.sql)
        self.assertGreaterEqual(self.sql.count("daily_provider_usage_cost_estimate"), 2)
        for view in (
            "client_totals", "daily_payment_ledger", "daily_free_usage",
            "daily_revenue", "daily_paid_generations",
            "daily_payment_reconciliation", "daily_token_refunds",
            "daily_provider_estimates", "daily_cash_refunds",
            "daily_provider_evidence",
            "daily_provider_usage", "daily_provider_usage_cost_estimate", "daily_tbank_receipts",
        ):
            self.assertIn(view, self.sql)


if __name__ == "__main__":
    unittest.main()
