"""Safety checks for the operator-invoked Timeweb staging role bootstrap."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "timeweb_staging_runtime_setup.sh"


class TimewebStagingSetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = SCRIPT.read_text(encoding="utf-8")

    def test_setup_script_has_valid_bash_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True, capture_output=True, text=True)

    def test_script_is_pinned_to_the_timeweb_staging_host(self):
        self.assertIn('EXPECTED_HOST="nabex-supabase-stage"', self.script)
        self.assertIn('[[ "$(hostname -s)" == "$EXPECTED_HOST" ]]', self.script)
        self.assertIn('[[ "$(id -u)" == "0" ]]', self.script)

    def test_script_refuses_public_postgres_port_bindings(self):
        self.assertIn("HostIp", self.script)
        self.assertIn('("127.0.0.1", "::1")', self.script)
        self.assertIn("non-loopback address", self.script)

    def test_script_requires_the_no_login_permission_role_and_all_aggregate_views(self):
        self.assertIn("nabex_analytics_mcp", self.script)
        for view in (
            "client_totals",
            "daily_payment_ledger",
            "daily_free_usage",
            "daily_payment_reconciliation",
            "daily_cash_refunds",
            "daily_token_refunds",
            "daily_provider_estimates",
            "daily_revenue",
            "daily_paid_generations",
            "daily_provider_evidence",
            "daily_provider_usage_cost_estimate",
            "daily_tbank_receipts",
        ):
            self.assertIn(f"('{view}')", self.script)

    def test_budget_database_is_private_and_table_is_not_granted(self):
        self.assertIn("PUBLIC CONNECT", self.script)
        self.assertIn("ALLOW_CONNECTIONS true", self.script)
        self.assertIn("ALLOW_CONNECTIONS false", self.script)
        self.assertIn("query_access_budget", self.script)
        self.assertIn("'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'", self.script)

    def test_runtime_login_is_non_inheriting_and_uses_only_permission_role(self):
        self.assertIn("nabex_analytics_runtime", self.script)
        self.assertIn("LOGIN NOINHERIT NOSUPERUSER", self.script)
        self.assertIn('PERMISSION_ROLE="nabex_analytics_mcp"', self.script)
        self.assertIn('RUNTIME_ROLE="nabex_analytics_runtime"', self.script)
        self.assertIn("GRANT $PERMISSION_ROLE TO $RUNTIME_ROLE", self.script)
        self.assertIn("SET ROLE $PERMISSION_ROLE", self.script)

    def test_secrets_are_generated_and_saved_without_console_output(self):
        self.assertIn("openssl rand -hex 32", self.script)
        self.assertIn("chmod 600", self.script)
        self.assertIn("NABEX_ANALYTICS_SUBJECT_HMAC_KEY", self.script)
        self.assertNotIn('printf "runtime_password=', self.script)


if __name__ == "__main__":
    unittest.main()
