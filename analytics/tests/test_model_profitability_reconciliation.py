import unittest
from decimal import Decimal
from analytics.model_profitability_reconciliation import reconcile_model_profitability


class ModelProfitabilityReconciliationTests(unittest.TestCase):
    def inputs(self):
        return dict(
            fifo={"policy": "fifo_paid_token_consumption", "unattributed_tokens": 0,
                  "full_history_verified": True,
                  "models": [{"model": "Seedance", "unattributed_tokens": 0,
                              "attributed_revenue_rub": Decimal("500")}]},
            provider_summaries={"kie": {"is_reconciled": True, "invoice_verified": True,
                                       "total_rub": Decimal("100"),
                                       "by_model": [{"model": "Seedance", "total_rub": Decimal("100")}]}},
            payment_fee_entries=[{"fee_id": "f1", "model": "Seedance", "amount_rub": "10"}],
            verified_scope_ref="scope:verified",
        )

    def test_caller_supplied_scope_reference_does_not_certify_profit(self):
        row = reconcile_model_profitability(**self.inputs())["models"][0]
        self.assertFalse(row["is_complete"])
        self.assertIsNone(row["contribution_rub"])
        self.assertIsNone(row["margin_pct"])
        self.assertIn("verified_reporting_scope", row["missing_evidence"])

    def test_unverified_scope_blocks_profit(self):
        args = self.inputs()
        args["verified_scope_ref"] = None
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["contribution_rub"])
        self.assertIn("verified_reporting_scope", row["missing_evidence"])

    def test_unattributed_tokens_block_profit(self):
        args = self.inputs()
        args["fifo"]["unattributed_tokens"] = 1
        args["fifo"]["models"][0]["unattributed_tokens"] = 1
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["revenue_rub"])
        self.assertIsNone(row["contribution_rub"])

    def test_unverified_provider_blocks_all_costs(self):
        args = self.inputs()
        args["provider_summaries"]["sunoapi"] = {
            "is_reconciled": False, "invoice_verified": False,
            "total_rub": None, "by_model": [],
        }
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["provider_cost_rub"])
        self.assertIsNone(row["contribution_rub"])

    def test_unallocated_fees_block_profit(self):
        args = self.inputs()
        args["payment_fee_entries"] = None
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["contribution_rub"])
        self.assertFalse(row["is_complete"])

    def test_empty_provider_scope_blocks_profit(self):
        args = self.inputs()
        args["provider_summaries"] = {}
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["provider_cost_rub"])
        self.assertIn("complete_provider_scope", row["missing_evidence"])

    def test_inconsistent_provider_subtotal_blocks_profit(self):
        args = self.inputs()
        args["provider_summaries"]["kie"]["total_rub"] = Decimal("200")
        row = reconcile_model_profitability(**args)["models"][0]
        self.assertIsNone(row["provider_cost_rub"])
        self.assertIsNone(row["contribution_rub"])
        self.assertIn("complete_provider_scope", row["missing_evidence"])

    def test_selected_history_without_unattributed_tokens_cannot_certify_profit(self):
        for flag in (None, False, 1, "true"):
            with self.subTest(flag=flag):
                args = self.inputs()
                if flag is None:
                    args["fifo"].pop("full_history_verified")
                else:
                    args["fifo"]["full_history_verified"] = flag
                row = reconcile_model_profitability(**args)["models"][0]
                self.assertIsNone(row["revenue_rub"])
                self.assertIsNone(row["contribution_rub"])
                self.assertIn("complete_fifo_history", row["missing_evidence"])
