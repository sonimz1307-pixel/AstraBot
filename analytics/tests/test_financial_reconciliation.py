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
            "source_coverage_verified": True,
            "source_coverage_authenticity_verified": True,
            "invoice_verified": True,
        }
        self.tbank_cash = {
            "gross_receipts_rub": Decimal("375.00"),
            "cash_refunds_rub": Decimal("25.01"),
            "payment_fees_rub": Decimal("5.00"),
        }

    def run_statement(self, **overrides):
        args = dict(
            payment_ids=["payment-1"],
            expected_refunds=[],
            expected_fee_ids=["fee-1"],
            expected_fee_source_system="processor-settlement",
            expected_fee_account_id="shop-main",
            fee_period_start="2026-12-01",
            fee_period_end="2027-01-01",
            provider_invoices={
                "kie": {
                    "source_documents": ["kie-december.csv"],
                    "expected_entry_ids": ["kie-entry-1"],
                    "expected_source_system": "kie-billing-export",
                    "expected_account_id": "kie-account-main",
                    "period_start": "2026-12-01",
                    "period_end": "2027-01-01",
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
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["cash_margin_pct"])
        self.assertEqual(result["verified_scope_ref"], "scope:december-2026")

    def test_arbitrary_scope_reference_cannot_unlock_profit_or_margin(self):
        result = self.run_statement(verified_scope_ref="verified-by-caller")
        self.assertEqual(result["verified_scope_ref"], "verified-by-caller")
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["cash_margin_pct"])

    def test_without_scope_attestation_profit_and_margin_remain_unknown(self):
        result = self.run_statement()
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["cash_margin_pct"])
        self.assertEqual(result["net_receipts"], Decimal("900.00"))

    def test_tbank_only_uses_the_manifest_without_yookassa_queries(self):
        with patch("analytics.financial_reconciliation.load_tbank_cash_statement",
                   return_value=self.tbank_cash) as load_tbank, patch(
            "analytics.financial_reconciliation.reconcile_yookassa_cash",
        ) as yookassa:
            result = reconcile_selected_cash_statement(self.billing, self.staging,
                                                       tbank_manifest_path="tbank.json")
        load_tbank.assert_called_once_with(self.billing, "tbank.json")
        yookassa.assert_not_called()
        self.assertIsNone(result["net_receipts"])
        self.assertEqual(result["cash_by_processor"], {"tbank": {
            "receipts": None, "cash_refunds": None, "payment_fees": None,
        }})
        self.assertEqual(result["recorded_cash_by_processor"]["tbank"], {
            "receipts": Decimal("375.00"), "cash_refunds": Decimal("25.01"),
            "payment_fees": Decimal("5.00"),
        })

    def test_combined_statement_adds_only_complete_components(self):
        with patch("analytics.financial_reconciliation.load_tbank_cash_statement",
                   return_value=self.tbank_cash):
            result = self.run_statement(tbank_manifest_path="tbank.json", verified_scope_ref="verified:combined")
        self.assertIsNone(result["receipts"])
        self.assertIsNone(result["cash_refunds"])
        self.assertIsNone(result["payment_fees"])
        self.assertEqual(result["recorded_cash_by_processor"]["tbank"]["receipts"], Decimal("375.00"))
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(result["cash_by_processor"]["yookassa"]["receipts"], Decimal("1000.00"))

        for field, component in (("cash_refunds_rub", "cash_refunds"), ("payment_fees_rub", "payment_fees")):
            with self.subTest(field=field), patch(
                "analytics.financial_reconciliation.load_tbank_cash_statement",
                return_value=dict(self.tbank_cash, **{field: None}),
            ):
                result = self.run_statement(tbank_manifest_path="tbank.json", verified_scope_ref="verified:combined")
            self.assertIsNone(result["receipts"])
            self.assertIsNone(result[component])
            self.assertIsNone(result["cash_surplus_after_tax"])

    def test_signed_yookassa_and_tbank_totals_are_not_added_without_cross_processor_identity_proof(self):
        authenticated = dict(
            self.tbank_cash,
            source_authenticity_verified=True,
            source_coverage_verified=True,
            release_eligible=True,
            verification_status="signed_manifest_verified",
        )
        with patch("pathlib.Path.read_bytes", return_value=b"fixture"), patch(
            "analytics.financial_reconciliation.load_authenticated_tbank_settlement_debits",
            return_value=authenticated,
        ):
            result = self.run_statement(
                tbank_settlement_paths=["bank.csv"],
                tbank_signed_manifest={"signed": "manifest"},
                tbank_source_system="tbank-business-export",
                tbank_account_id="settlement-main",
                tbank_period_start="2026-06-01",
                tbank_period_end="2026-07-01",
            )
        self.assertTrue(result["cash_by_processor"]["tbank"]["receipts"] is not None)
        self.assertEqual(result["cash_by_processor"]["yookassa"]["receipts"], Decimal("1000.00"))
        self.assertFalse(result["cross_processor_identity_verified"])
        self.assertEqual(result["cross_processor_status"], "cross_processor_identity_unverified")
        self.assertIsNone(result["receipts"])
        self.assertIsNone(result["cash_refunds"])
        self.assertIsNone(result["payment_fees"])
        self.assertIsNone(result["net_receipts"])

    def test_requires_an_explicit_processor_selection(self):
        with self.assertRaisesRegex(ValueError, "Select YooKassa payments or a T-Bank settlement source"):
            reconcile_selected_cash_statement(self.billing, self.staging)
        with self.assertRaisesRegex(ValueError, "YooKassa evidence requires"):
            reconcile_selected_cash_statement(self.billing, self.staging, tbank_manifest_path="tbank.json",
                                              expected_refunds=[])

    def test_signed_tbank_register_is_passed_through_authenticated_importer(self):
        authenticated = dict(
            self.tbank_cash,
            source_authenticity_verified=True,
            source_coverage_verified=True,
            release_eligible=True,
            verification_status="signed_manifest_verified",
        )
        with patch("pathlib.Path.read_bytes", return_value=b"fixture"), patch(
            "analytics.financial_reconciliation.load_authenticated_tbank_settlement_debits",
            return_value=authenticated,
        ) as load:
            result = self.run_statement(
                tbank_settlement_paths=["bank.csv"],
                tbank_signed_manifest={"signed": "manifest"},
                tbank_source_system="tbank-business-export",
                tbank_account_id="settlement-main",
                tbank_period_start="2026-06-01",
                tbank_period_end="2026-07-01",
            )
        load.assert_called_once()
        self.assertEqual(result["cash_by_processor"]["tbank"]["receipts"], Decimal("375.00"))
        self.assertIsNone(result["cash_by_processor"]["tbank"]["cash_refunds"])
        self.assertIsNone(result["net_receipts"])

    def test_original_tbank_register_combines_fees_but_leaves_refunds_unknown(self):
        register = dict(gross_receipts_rub=Decimal("125.01"), bank_fees_rub=Decimal("3.75"),
                        fiscalization_agent_fees_rub=Decimal("0.25"), listed_transfer_rub=Decimal("121.01"))
        with patch("analytics.financial_reconciliation.load_tbank_settlement_debits", return_value=register) as load:
            result = self.run_statement(tbank_settlement_paths=["register.csv"], verified_scope_ref="verified:combined")
        load.assert_called_once_with(self.billing, ["register.csv"])
        self.assertIsNone(result["receipts"])
        self.assertIsNone(result["payment_fees"])
        self.assertEqual(result["recorded_cash_by_processor"]["tbank"]["receipts"], Decimal("125.01"))
        self.assertEqual(result["tbank_register"], register)
        self.assertEqual(result["cash_by_processor"]["yookassa"]["cash_refunds"], Decimal("100.00"))
        self.assertIsNone(result["cash_by_processor"]["tbank"]["cash_refunds"])
        self.assertIsNone(result["cash_refunds"])
        self.assertIsNone(result["net_receipts"])
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_rejects_both_tbank_input_forms_before_reading_sources(self):
        with patch("analytics.financial_reconciliation.load_tbank_cash_statement") as manifest, patch(
            "analytics.financial_reconciliation.load_tbank_settlement_debits",
        ) as register, self.assertRaisesRegex(ValueError, "Select either the T-Bank"):
            reconcile_selected_cash_statement(
                self.billing, self.staging, tbank_manifest_path="tbank.json", tbank_settlement_paths=["register.csv"],
            )
        manifest.assert_not_called()
        register.assert_not_called()

    def test_unsigned_provider_coverage_never_enters_financial_statement(self):
        unsigned = dict(self.invoice, source_coverage_authenticity_verified=False,
                        invoice_verified=False)
        with patch("analytics.financial_reconciliation.reconcile_yookassa_cash",
                   return_value=self.cash), patch(
            "analytics.financial_reconciliation.reconcile_imported_provider_costs",
            return_value=unsigned,
        ):
            result = reconcile_selected_cash_statement(
                self.billing, self.staging,
                payment_ids=["payment-1"], expected_refunds=[], expected_fee_ids=["fee-1"],
                provider_invoices={"kie": {
                    "source_documents": ["kie.csv"],
                    "expected_entry_ids": ["kie-entry-1"],
                    "expected_source_system": "kie-billing-export",
                    "expected_account_id": "kie-account-main",
                    "period_start": "2026-12-01",
                    "period_end": "2027-01-01",
                }},
                operating_expense_entries=[], tax_entries=[],
                verified_scope_ref="scope:december-2026",
            )
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])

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
