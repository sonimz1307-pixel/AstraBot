import unittest
from pathlib import Path


class PartnerRefundMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.sql = (root / "sql/20261214_partner_commission_refunds.sql").read_text(encoding="utf-8")

    def test_migration_has_fail_closed_schema_preflight_and_transaction(self):
        self.assertTrue(self.sql.lstrip().startswith("--"))
        self.assertIn("BEGIN;", self.sql)
        self.assertIn("partner refund migration preflight failed", self.sql)
        self.assertIn("partner_apply_topup_commission(bigint,text,numeric,integer,text,jsonb)", self.sql)
        self.assertTrue(self.sql.rstrip().endswith("COMMIT;"))

    def test_refund_event_identity_and_financial_bounds_are_idempotent(self):
        self.assertIn("UNIQUE (payment_provider, provider_account, refund_id)", self.sql)
        self.assertIn("partner refunds exceed original payment amount", self.sql)
        self.assertIn("conflicting partner refund identity or amount", self.sql)
        self.assertIn("partner_record_payment_refund_snapshot", self.sql)
        self.assertIn("stale T-Bank refund snapshot", self.sql)

    def test_refund_and_debt_functions_are_security_definer_and_service_role_only(self):
        for name in (
            "partner_record_payment_refund",
            "partner_record_payment_refund_snapshot",
            "partner_apply_topup_commission_v2",
            "partner_reconcile_payment_refunds",
        ):
            self.assertIn(f"FUNCTION public.{name}", self.sql)
        self.assertGreaterEqual(self.sql.count("SECURITY DEFINER"), 6)
        self.assertIn("TO service_role", self.sql)
        self.assertIn("FROM PUBLIC, anon, authenticated", self.sql)

    def test_partial_refunds_are_proportional_and_retries_do_not_double_reverse(self):
        self.assertIn("round(v_commission.commission_amount_rub * v_refunded", self.sql)
        self.assertIn("v_delta := v_target - v_commission.reversed_commission_amount_rub", self.sql)
        self.assertIn("commission_reversed_rub = commission_reversed_rub + v_delta", self.sql)
        self.assertIn("partner_commission_debt_offsets", self.sql)
        self.assertIn("reversed_offset_rub", self.sql)

    def test_paid_or_pending_partner_funds_are_tracked_as_debt_not_silently_removed(self):
        self.assertIn("reversal_debt_rub", self.sql)
        self.assertIn("partner_refund_debt_unsettled", self.sql)
        self.assertIn("partner_apply_refund_debt_after_payout_reject", self.sql)
        self.assertIn("partner_apply_available_refund_debt", self.sql)

    def test_existing_commission_calculation_is_preserved_behind_new_wrapper(self):
        self.assertIn("public.partner_apply_topup_commission(", self.sql)
        self.assertIn("partner_apply_topup_commission_v2", self.sql)


if __name__ == "__main__":
    unittest.main()
