import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from analytics.model_profitability_reader import read_selected_model_profitability


class ModelProfitabilityReaderTests(unittest.TestCase):
    def run_with_payment_fees(self, *, allocations=None, history_verified=True, **fee_inputs):
        fifo = {
            "policy": "fifo_paid_token_consumption", "full_history_verified": history_verified,
            "unattributed_tokens": 0,
            "models": [{"model": "Seedance", "unattributed_tokens": 0,
                        "attributed_revenue_rub": Decimal("500")}],
            "allocations": allocations if allocations is not None else [
                {"payment_id": "tb-order-1", "charge_id": "charge-1", "model": "Seedance"},
            ],
        }
        with patch("analytics.model_profitability_reader.reconcile_token_revenue", return_value=fifo):
            return read_selected_model_profitability(
                None, None, generation_entries=[{"charge_ref": "charge-1"}], **fee_inputs,
            )["models"][0]

    def test_reads_independently_verified_fee_for_exact_fifo_payment_and_charge(self):
        entry = dict(fee_id="fee-1", payment_id="tb-order-1", charge_ref="charge-1", model="Seedance",
                     source_ref="verified:fee-record-1", amount_rub="7.23")
        row = self.run_with_payment_fees(payment_fee_entries=[entry], expected_payment_fee_ids=["fee-1"])
        self.assertEqual(row["payment_fees_rub"], Decimal("7.23"))
        self.assertNotIn("model_payment_fee_attribution", row["missing_evidence"])
        self.assertIsNone(row["contribution_rub"])
        self.assertIn("verified_reporting_scope", row["missing_evidence"])

    def test_requires_fee_coverage_and_complete_fifo_history(self):
        row = self.run_with_payment_fees(payment_fee_entries=[])
        self.assertIsNone(row["payment_fees_rub"])
        row = self.run_with_payment_fees(payment_fee_entries=[], expected_payment_fee_ids=[])
        self.assertIsNone(row["payment_fees_rub"])
        row = self.run_with_payment_fees(payment_fee_entries=[], expected_payment_fee_ids=[], history_verified=False)
        self.assertIsNone(row["payment_fees_rub"])

    def test_rejects_mismatched_fee_evidence(self):
        entry = dict(fee_id="fee-1", payment_id="tb-order-1", charge_ref="charge-1", model="Seedance",
                     source_ref="verified:fee-record-1", amount_rub="7.23")
        for field in ("payment_id", "charge_ref", "model", "source_ref"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "Model payment fee"):
                self.run_with_payment_fees(payment_fee_entries=[dict(entry, **{field: None if field == "source_ref" else "unexpected"})],
                                          expected_payment_fee_ids=["fee-1"])
        with self.assertRaisesRegex(ValueError, "does not match the independently verified IDs"):
            self.run_with_payment_fees(payment_fee_entries=[], expected_payment_fee_ids=["fee-1"])
        with self.assertRaisesRegex(ValueError, "Duplicate model payment fee ID"):
            self.run_with_payment_fees(payment_fee_entries=[entry, entry], expected_payment_fee_ids=["fee-1"])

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
            "is_reconciled": True, "invoice_verified": True, "source_coverage_verified": True,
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
            reporting_start_at=None, reporting_end_at=None, replay_staging_merges=False,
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

    def test_reporting_window_matches_invoices_only_to_in_period_debits(self):
        start = "2026-06-01T00:00:00+03:00"
        end = "2026-07-01T00:00:00+03:00"
        fifo = dict(policy="fifo_paid_token_consumption", full_history_verified=True, unattributed_tokens=0,
                    models=[dict(model="Seedance", unattributed_tokens=0, attributed_revenue_rub=Decimal("500"))],
                    charge_times={"current-charge": None}, period_start=start, period_end_exclusive=end,
                    reporting_timezone="Europe/Moscow")
        summary = dict(is_reconciled=True, invoice_verified=True, source_coverage_verified=True, total_rub=Decimal("100"),
                       by_model=[dict(model="Seedance", total_rub=Decimal("100"))])
        for extra in ([], ["historical-charge"]):
            with self.subTest(extra=extra), patch(
                "analytics.model_profitability_reader.reconcile_token_revenue", return_value=fifo,
            ), patch(
                "analytics.model_profitability_reader.reconcile_imported_provider_costs",
                return_value=dict(summary, matched_charge_refs=["current-charge", *extra]),
            ):
                result = read_selected_model_profitability(
                    None, None, generation_entries=[dict(charge_ref="current-charge"), dict(charge_ref="historical-charge")],
                    reporting_start_at=datetime.fromisoformat(start), reporting_end_at=datetime.fromisoformat(end),
                    provider_invoices={"kie": dict(source_documents=["invoice.csv"], expected_entry_ids=["cost-1"])},
                )
            self.assertEqual(result["generation_scope_matched"], not extra)
            self.assertEqual(result["period_end_exclusive"], end)
            self.assertEqual(result["models"][0]["provider_cost_rub"], None if extra else Decimal("100"))
            self.assertIsNone(result["models"][0]["contribution_rub"])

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
                    "is_reconciled": True, "invoice_verified": True, "source_coverage_verified": True,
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
