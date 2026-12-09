import unittest
from decimal import Decimal
from unittest.mock import patch

from analytics.model_profitability_reader import read_selected_model_profitability


class ModelProfitabilityReaderTests(unittest.TestCase):
    def test_reads_sources_without_certifying_unverified_scope(self):
        billing, staging = object(), object()
        fifo = {
            "policy": "fifo_paid_token_consumption", "full_history_verified": True,
            "unattributed_tokens": 0, "models": [
                {"model": "Seedance", "unattributed_tokens": 0,
                 "attributed_revenue_rub": Decimal("500")},
            ],
        }
        costs = {
            "is_reconciled": True, "invoice_verified": True,
            "total_rub": Decimal("100"),
            "matched_charge_refs": ["charge-1"],
            "by_model": [{"model": "Seedance", "total_rub": Decimal("100")}],
        }
        generations = [{"charge_ref": "charge-1", "model": "Seedance"}]
        with patch("analytics.model_profitability_reader.reconcile_token_revenue",
                   return_value=fifo) as revenue_reader, patch(
            "analytics.model_profitability_reader.reconcile_imported_provider_costs",
            return_value=costs,
        ) as cost_reader:
            result = read_selected_model_profitability(
                billing, staging, payment_ids=["payment-1"],
                generation_entries=generations, tbank_manifest_path="settlement.json", provider_invoices={
                    "kie": {"source_documents": ["invoice.csv"], "expected_entry_ids": ["cost-1"]},
                },
            )
        revenue_reader.assert_called_once_with(
            billing, payment_ids=["payment-1"], generation_entries=generations,
            replay_full_history=True, verified_bonus_credits=(), tbank_manifest_path="settlement.json",
        )
        cost_reader.assert_called_once_with(
            staging, billing, provider="kie",
            source_documents=["invoice.csv"], expected_entry_ids=["cost-1"],
        )
        self.assertTrue(result["generation_scope_matched"])
        row = result["models"][0]
        self.assertEqual(row["revenue_rub"], Decimal("500"))
        self.assertEqual(row["provider_cost_rub"], Decimal("100"))
        self.assertIsNone(row["contribution_rub"])
        self.assertFalse(row["is_complete"])
        self.assertIn("verified_reporting_scope", row["missing_evidence"])
        self.assertIn("model_payment_fee_attribution", row["missing_evidence"])

    def test_rejects_noncanonical_provider_before_reading_sources(self):
        with patch("analytics.model_profitability_reader.reconcile_token_revenue") as reader:
            with self.assertRaisesRegex(ValueError, "canonical provider"):
                read_selected_model_profitability(
                    None, None, payment_ids=[], generation_entries=[],
                    provider_invoices={" KIE": {}},
                )
            reader.assert_not_called()

    def test_source_error_is_not_converted_to_zero(self):
        with patch("analytics.model_profitability_reader.reconcile_token_revenue",
                   side_effect=ValueError("incomplete ledger history")):
            with self.assertRaisesRegex(ValueError, "incomplete ledger history"):
                read_selected_model_profitability(
                    None, None, payment_ids=[], generation_entries=[],
                )

    def test_missing_extra_or_duplicate_charge_coverage_withholds_costs(self):
        fifo = {
            "policy": "fifo_paid_token_consumption", "full_history_verified": True,
            "unattributed_tokens": 0, "models": [
                {"model": "Seedance", "unattributed_tokens": 0,
                 "attributed_revenue_rub": Decimal("500")},
            ],
        }
        for refs in ([], ["other-charge"], ["charge-1", "other-charge"],
                     ["charge-1", "charge-1"]):
            with self.subTest(refs=refs):
                costs = {
                    "is_reconciled": True, "invoice_verified": True,
                    "total_rub": Decimal("100"), "matched_charge_refs": refs,
                    "by_model": [{"model": "Seedance", "total_rub": Decimal("100")}],
                }
                with patch("analytics.model_profitability_reader.reconcile_token_revenue",
                           return_value=fifo), patch(
                    "analytics.model_profitability_reader.reconcile_imported_provider_costs",
                    return_value=costs,
                ):
                    result = read_selected_model_profitability(
                        None, None, payment_ids=["payment-1"],
                        generation_entries=[{"charge_ref": "charge-1", "model": "Seedance"}],
                        provider_invoices={"kie": {"source_documents": ["invoice.csv"],
                                                    "expected_entry_ids": ["cost-1"]}},
                    )
                self.assertFalse(result["generation_scope_matched"])
                row = result["models"][0]
                self.assertIsNone(row["provider_cost_rub"])
                self.assertIsNone(row["contribution_rub"])
                self.assertIn("matching_generation_scope", row["missing_evidence"])
