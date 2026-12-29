from decimal import Decimal
import unittest
from unittest.mock import patch

from analytics.tbank_cash_reconciliation import reconcile_tbank_cash


class TBankCashReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.order_id = "00000000-0000-4000-8000-000000000001"
        self.payment_id = "100001"
        self.connection = object()
        reader = patch("analytics.tbank_cash_reconciliation._read_verified_tbank_orders", return_value={
            self.order_id: dict(bank_payment_id=self.payment_id, amount_kopecks=10000, is_subscription=False),
        })
        reader.start()
        self.addCleanup(reader.stop)
        self.entry = dict(entry_id="operation-1", order_id=self.order_id, bank_payment_id=self.payment_id,
                          source_ref="verified-refund-operation", currency="RUB", amount_kopecks=2500)

    def reconcile(self, **kwargs):
        return reconcile_tbank_cash(self.connection, order_ids=[self.order_id], **kwargs)

    def test_recorded_outflows_do_not_prove_coverage(self):
        fee = dict(self.entry, entry_id="fee-1", source_ref="verified-fee-operation", amount_kopecks=100)
        result = self.reconcile(refund_entries=[self.entry], fee_entries=[fee])
        self.assertEqual(result["recorded_cash_refunds_rub"], Decimal("25.00"))
        self.assertEqual(result["recorded_payment_fees_rub"], Decimal("1.00"))
        self.assertIsNone(result["net_after_fees_rub"])

    def test_caller_supplied_expected_ids_never_certify_cash_outflow_scope(self):
        result = self.reconcile(expected_refund_ids=[], expected_fee_ids=[])
        self.assertTrue(result["refund_selection_matches"])
        self.assertTrue(result["fee_selection_matches"])
        self.assertIsNone(result["cash_refunds_rub"])
        self.assertIsNone(result["payment_fees_rub"])
        self.assertIsNone(result["net_after_fees_rub"])
        self.assertFalse(result["cash_scope_authenticated"])
        self.assertFalse(result["release_eligible"])
        fee = dict(self.entry, entry_id="operation-1", source_ref="verified-fee-operation", amount_kopecks=0)
        result = self.reconcile(expected_refund_ids=[], expected_fee_ids=["operation-1"], fee_entries=[fee])
        self.assertTrue(result["fee_selection_matches"])
        self.assertIsNone(result["net_after_fees_rub"])

    def test_rejects_mismatched_bank_identity_and_non_integer_money(self):
        for update in ({"bank_payment_id": "100002"}, {"amount_kopecks": True}, {"currency": "USD"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.reconcile(fee_entries=[dict(self.entry, **update)])

    def test_rejects_duplicate_outflows_and_refunds_over_original_amount(self):
        with self.assertRaisesRegex(ValueError, "unique entry ID"):
            self.reconcile(refund_entries=[self.entry, self.entry])
        with self.assertRaisesRegex(ValueError, "exceed the original payment amount"):
            self.reconcile(refund_entries=[self.entry, dict(self.entry, entry_id="operation-2",
                                                           source_ref="verified-refund-operation-2",
                                                           amount_kopecks=7501)])

    def test_rejects_duplicate_source_ref_with_distinct_entry_ids(self):
        duplicate = dict(self.entry, entry_id="operation-2")
        with self.assertRaisesRegex(ValueError, "Duplicate T-Bank source_ref"):
            self.reconcile(refund_entries=[self.entry, duplicate])

    def test_rejects_same_source_ref_classified_as_refund_and_fee(self):
        fee = dict(self.entry, entry_id="fee-1", amount_kopecks=100)
        with self.assertRaisesRegex(ValueError, "Duplicate T-Bank source_ref"):
            self.reconcile(refund_entries=[self.entry], fee_entries=[fee])

    def test_rejects_missing_or_unexpected_export_entries(self):
        with self.assertRaisesRegex(ValueError, "independently verified IDs"):
            self.reconcile(refund_entries=[self.entry], expected_refund_ids=[])
        with self.assertRaisesRegex(ValueError, "independently verified IDs"):
            self.reconcile(expected_fee_ids=["operation-2"])
