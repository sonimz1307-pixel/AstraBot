import unittest
from decimal import Decimal
from unittest.mock import patch

from analytics.financial_reconciliation import reconcile_selected_cash_statement


class FinancialReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.billing = object()
        self.staging = object()
        self.cash = {
            "gross_receipts_rub": Decimal("1000.00"),
            "cash_refunds_rub": Decimal("100.00"),
            "payment_fees_rub": Decimal("30.00"),
        }
        self.invoice = {
            "is_reconciled": True,
            "total_rub": Decimal("250.00"),
        }

    def run_statement(self, **overrides):
        args = dict(
            payment_ids=["payment-1"],
            expected_refunds=[],
            expected_fee_ids=["fee-1"],
            provider_invoices={
                "kie": {
                    "source_documents": ["kie-december.csv"],
                    "expected_entry_ids": ["kie-entry-1"],
                }
            },
            operating_expense_entries=[{
                "source_document": "operating.csv",
                "entry_id": "rent-1",
                "amount_rub": "100.00",
            }],
            tax_entries=[{
                "source_document": "tax.csv",
                "entry_id": "tax-1",
                "amount_rub": "70.00",
            }],
        )
        args.update(overrides)
        with patch("analytics.financial_reconciliation.reconcile_yookassa_cash",
                   return_value=self.cash), patch(
            "analytics.financial_reconciliation.reconcile_imported_provider_costs",
            return_value=self.invoice,
        ):
            return reconcile_selected_cash_statement(
                self.billing, self.staging, **args
            )

    def test_complete_reconciliation_requires_verified_scope_attestation(self):
        result = self.run_statement(verified_scope_ref="scope:december-2026")
        self.assertEqual(result["net_receipts"], Decimal("900.00"))
        self.assertEqual(result["provider_costs"], Decimal("250.00"))
        self.assertEqual(result["cash_surplus_after_tax"], Decimal("450.00"))
        self.assertEqual(result["cash_margin_pct"], Decimal("50.0"))
        self.assertEqual(result["verified_scope_ref"], "scope:december-2026")

    def test_without_scope_attestation_profit_and_margin_remain_unknown(self):
        result = self.run_statement()
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["cash_margin_pct"])
        self.assertEqual(result["net_receipts"], Decimal("900.00"))

    def test_unreconciled_provider_invoice_keeps_total_and_profit_unknown(self):
        with patch("analytics.financial_reconciliation.reconcile_yookassa_cash",
                   return_value=self.cash), patch(
            "analytics.financial_reconciliation.reconcile_imported_provider_costs",
            return_value={"is_reconciled": False, "total_rub": None},
        ):
            result = reconcile_selected_cash_statement(
                self.billing, self.staging,
                payment_ids=["payment-1"],
                expected_refunds=[],
                expected_fee_ids=["fee-1"],
                provider_invoices={"kie": {"source_documents": ["kie.csv"],
                                           "expected_entry_ids": ["kie-entry-1"]}},
                operating_expense_entries=[],
                tax_entries=[],
                verified_scope_ref="scope:december-2026",
            )
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["provider_costs_by_provider"]["kie"])

    def test_missing_invoice_selection_is_not_treated_as_zero(self):
        result = self.run_statement(provider_invoices=None,
                                    verified_scope_ref="scope:december-2026")
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_empty_provider_invoice_mapping_is_not_verified_zero_cost(self):
        result = self.run_statement(
            provider_invoices={},
            verified_scope_ref="scope:december-2026",
        )
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_duplicate_expense_and_tax_evidence_is_rejected(self):
        duplicate = {
            "source_document": "shared.csv",
            "entry_id": "same-line",
            "amount_rub": "10.00",
        }
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.run_statement(
                operating_expense_entries=[duplicate],
                tax_entries=[duplicate],
                verified_scope_ref="scope:december-2026",
            )

    def test_invalid_scope_reference_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "verified scope reference"):
            self.run_statement(verified_scope_ref=" scope ")

if __name__ == "__main__":
    unittest.main()
