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


if __name__ == "__main__":
    unittest.main()
