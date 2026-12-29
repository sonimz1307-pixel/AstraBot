import unittest
from decimal import Decimal

from analytics.model_profitability import calculate_model_profitability


class ModelProfitabilityTests(unittest.TestCase):
    def entries(self):
        return {
            "revenue_entries": [{"revenue_id": "r1", "model": "Seedance 2.5", "amount_rub": "1000"}],
            "provider_cost_entries": [{"entry_id": "c1", "model": "Seedance 2.5", "amount_rub": "250"}],
            "payment_fee_entries": [{"fee_id": "f1", "model": "Seedance 2.5", "amount_rub": "30"}],
        }

    def test_calculates_only_explicitly_attributed_model_profit(self):
        result = calculate_model_profitability(**self.entries())["models"][0]
        self.assertEqual(result["contribution_rub"], Decimal("720.00"))
        self.assertEqual(result["margin_pct"], Decimal("72.00"))
        self.assertTrue(result["is_complete"])

    def test_unknown_revenue_source_keeps_profit_unknown(self):
        args = self.entries()
        args["revenue_entries"] = None
        result = calculate_model_profitability(**args)["models"][0]
        self.assertIsNone(result["contribution_rub"])
        self.assertIn("revenue_source", result["missing_evidence"])

    def test_unknown_provider_cost_keeps_profit_unknown(self):
        args = self.entries()
        args["provider_cost_entries"][0]["amount_rub"] = None
        result = calculate_model_profitability(**args)["models"][0]
        self.assertIsNone(result["contribution_rub"])
        self.assertIn("provider_cost:c1", result["missing_evidence"])

    def test_shared_payment_fees_are_not_silently_ignored(self):
        args = self.entries()
        args["payment_fee_entries"] = None
        result = calculate_model_profitability(**args)["models"][0]
        self.assertIsNone(result["contribution_rub"])
        self.assertIn("model_payment_fee_attribution", result["missing_evidence"])

    def test_missing_model_revenue_does_not_get_allocated(self):
        args = self.entries()
        args["revenue_entries"] = []
        result = calculate_model_profitability(**args)["models"][0]
        self.assertIsNone(result["contribution_rub"])
        self.assertIn("model_revenue", result["missing_evidence"])

    def test_fee_export_for_another_model_does_not_imply_zero_fee(self):
        args = self.entries()
        args["payment_fee_entries"] = [
            {"fee_id": "f-other", "model": "Kling", "amount_rub": "12"}
        ]
        result = next(
            row for row in calculate_model_profitability(**args)["models"]
            if row["model"] == "Seedance 2.5"
        )
        self.assertIsNone(result["payment_fees_rub"])
        self.assertIsNone(result["contribution_rub"])
        self.assertIn("model_payment_fee_attribution", result["missing_evidence"])

    def test_empty_verified_sources_return_no_models(self):
        result = calculate_model_profitability(
            revenue_entries=[], provider_cost_entries=[], payment_fee_entries=[]
        )
        self.assertEqual(result, {"models": [], "model_count": 0})

    def test_duplicate_ids_and_invalid_money_are_rejected(self):
        args = self.entries()
        args["provider_cost_entries"].append(args["provider_cost_entries"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            calculate_model_profitability(**args)
        args = self.entries()
        args["revenue_entries"][0]["amount_rub"] = "NaN"
        with self.assertRaises(ValueError):
            calculate_model_profitability(**args)

    def test_verified_empty_fee_export_counts_as_zero_for_model(self):
        args = self.entries()
        args["payment_fee_entries"] = []
        result = calculate_model_profitability(**args)["models"][0]
        self.assertEqual(result["payment_fees_rub"], Decimal("0.00"))
        self.assertEqual(result["contribution_rub"], Decimal("750.00"))
        self.assertTrue(result["is_complete"])

    def test_loss_is_reported_without_clamping(self):
        args = self.entries()
        args["provider_cost_entries"][0]["amount_rub"] = "1200"
        result = calculate_model_profitability(**args)["models"][0]
        self.assertEqual(result["contribution_rub"], Decimal("-230.00"))
        self.assertEqual(result["margin_pct"], Decimal("-23.00"))


    def test_fifo_paid_revenue_flows_into_evidence_based_model_profitability(self):
        from datetime import datetime, timezone
        from analytics.token_revenue_attribution import attribute_paid_token_revenue

        credited_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        charged_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
        attribution = attribute_paid_token_revenue(
            paid_topups=[{
                "user_id": 41, "payment_id": "payment-41", "tokens": 100,
                "amount_rub": "1000", "credited_at": credited_at,
            }],
            token_debits=[{
                "user_id": 41, "charge_id": "charge-41", "tokens": 50,
                "model": "Seedance 2.5", "charged_at": charged_at,
            }],
        )
        model_revenue = attribution["models"][0]
        self.assertEqual(model_revenue["attributed_revenue_rub"], Decimal("500"))

        result = calculate_model_profitability(
            revenue_entries=[{
                "revenue_id": "fifo:charge-41",
                "model": model_revenue["model"],
                "amount_rub": model_revenue["attributed_revenue_rub"],
            }],
            provider_cost_entries=[{
                "entry_id": "invoice:seedance-41",
                "model": "Seedance 2.5",
                "amount_rub": "100",
            }],
            payment_fee_entries=[{
                "fee_id": "fee:payment-41",
                "model": "Seedance 2.5",
                "amount_rub": "10",
            }],
        )["models"][0]

        self.assertEqual(result["revenue_rub"], Decimal("500"))
        self.assertEqual(result["provider_cost_rub"], Decimal("100"))
        self.assertEqual(result["payment_fees_rub"], Decimal("10"))
        self.assertEqual(result["contribution_rub"], Decimal("390"))
        self.assertEqual(result["margin_pct"], Decimal("78.00"))
        self.assertTrue(result["is_complete"])


if __name__ == "__main__":
    unittest.main()
