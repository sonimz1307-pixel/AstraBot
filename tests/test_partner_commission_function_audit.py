from pathlib import Path
import unittest

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_commission_function_audit.sql").read_text()


class PartnerCommissionFunctionAudit(unittest.TestCase):
    def test_is_read_only(self):
        self.assertIn("BEGIN READ ONLY;", SQL)
        self.assertTrue(SQL.rstrip().endswith("ROLLBACK;"))
        upper = SQL.upper()
        for forbidden in ("CREATE FUNCTION", "CREATE OR REPLACE", "INSERT INTO",
                          "UPDATE ", "DELETE FROM", "ALTER FUNCTION", "DROP FUNCTION"):
            self.assertNotIn(forbidden, upper)

    def test_inspects_both_deployed_rpc_names(self):
        self.assertIn("'partner_apply_topup_commission'", SQL)
        self.assertIn("'partner_apply_topup_commission_guarded'", SQL)

    def test_returns_exact_deployed_function_definitions(self):
        self.assertIn("pg_get_functiondef(p.oid)", SQL)
        self.assertIn("s.definition AS function_definition", SQL)
        self.assertIn("BEGIN READ ONLY;", SQL)

    def test_checks_fixed_rate_and_duplicate_guard(self):
        self.assertIn("v_percent", SQL)
        self.assertIn("all_explicit_percent_assignments_are_10", SQL)
        self.assertIn("unique_violation", SQL)
        self.assertIn("partner_commissions_source_payment_id_key", SQL)
        self.assertIn("source_payment_unique", SQL)
