from pathlib import Path
import unittest

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_commission_schema_audit.sql").read_text()


class PartnerCommissionSchemaAudit(unittest.TestCase):
    def test_is_read_only(self):
        self.assertIn("BEGIN READ ONLY;", SQL)
        self.assertTrue(SQL.rstrip().endswith("ROLLBACK;"))
        upper = SQL.upper()
        for forbidden in ("CREATE ", "INSERT INTO", "UPDATE ", "DELETE FROM",
                          "ALTER ", "DROP ", "TRUNCATE ", "GRANT ", "REVOKE "):
            self.assertNotIn(forbidden, upper)

    def test_covers_live_rpc_definitions(self):
        self.assertIn("'partner_apply_topup_commission'", SQL)
        self.assertIn("'partner_apply_topup_commission_guarded'", SQL)
        self.assertIn("pg_get_functiondef(p.oid)", SQL)

    def test_covers_partner_and_payment_schema(self):
        for table in (
            "partner_profiles", "partner_referrals", "partner_commissions",
            "partner_balances", "partner_payouts",
            "nabex_tbank_orders", "yookassa_payment_intents",
        ):
            self.assertIn(f"'{table}'", SQL)

    def test_covers_token_ledger_and_runtime_rpc_permissions(self):
        self.assertIn("'workspace_accounts'", SQL)
        self.assertIn("'bot_balance_ledger'", SQL)
        self.assertIn("'nabex_balance_change'", SQL)
        for rpc in ("partner_create_payout", "partner_create_payout_idempotent"):
            self.assertGreaterEqual(SQL.count(f"'{rpc}'"), 3)
        self.assertIn("pg_catalog.aclexplode", SQL)
        self.assertIn("information_schema.routine_privileges", SQL)

    def test_audits_private_reward_schema_objects_and_rls(self):
        self.assertIn("partner_rewards_private", SQL)
        self.assertIn("c.relrowsecurity", SQL)
        self.assertIn("c.relforcerowsecurity", SQL)
        self.assertIn("pg_get_userbyid(c.relowner)", SQL)
        self.assertIn("OR c.table_schema = 'partner_rewards_private'", SQL)

    def test_covers_private_token_reward_tables_and_refund_bridges(self):
        self.assertIn("c.table_schema = 'partner_rewards_private'", SQL)
        self.assertIn("schemaname = 'partner_rewards_private'", SQL)
        self.assertIn("table_schema = 'partner_rewards_private'", SQL)
        self.assertIn("'token_purchase_events'", SQL)
        self.assertIn("'provider_refund_evidence'", SQL)
        self.assertIn("'nabex_record_provider_refund_evidence'", SQL)
        self.assertIn("'nabex_list_partner_token_payments_for_refund_audit'", SQL)

    def test_covers_constraints_indexes_and_triggers(self):
        self.assertIn("pg_get_constraintdef", SQL)
        self.assertIn("pg_catalog.pg_indexes", SQL)
        self.assertIn("pg_get_triggerdef", SQL)
        self.assertIn("trigger_function_definition", SQL)
