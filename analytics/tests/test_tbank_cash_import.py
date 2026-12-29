import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analytics.tbank_cash_import import load_tbank_cash_statement


class TBankCashImportTests(unittest.TestCase):
    order_id = "00000000-0000-4000-8000-000000000001"
    header = "entry_id,order_id,bank_payment_id,source_ref,currency,amount_kopecks\n"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manifest = self.root / "manifest.json"
        self.connection = object()

    def write_manifest(self, **fields):
        self.manifest.write_text(json.dumps({"order_ids": [self.order_id], **fields}), encoding="utf-8")

    @patch("analytics.tbank_cash_reconciliation._read_verified_tbank_orders")
    def test_import_preserves_exact_amount_and_requires_independent_coverage(self, orders):
        orders.return_value = {
            self.order_id: dict(bank_payment_id="00001", amount_kopecks=10001, is_subscription=False),
        }
        (self.root / "fees.csv").write_text(
            self.header + f"fee-1,{self.order_id},00001,registry-a,RUB,301\n", encoding="utf-8-sig",
        )
        self.write_manifest(fee_files=["fees.csv"])
        result = load_tbank_cash_statement(self.connection, self.manifest)
        self.assertEqual(result["recorded_payment_fees_rub"], Decimal("3.01"))
        self.assertIsNone(result["net_after_fees_rub"])

        self.write_manifest(fee_files=["fees.csv"], expected_fee_ids=["fee-1"], expected_refund_ids=[])
        result = load_tbank_cash_statement(self.connection, self.manifest)
        self.assertIsNone(result["net_after_fees_rub"])
        self.assertEqual(result["recorded_payment_fees_rub"], Decimal("3.01"))
        self.assertFalse(result["source_authenticity_verified"])
        self.assertFalse(result["source_coverage_verified"])
        orders.assert_called_with(self.connection, [self.order_id])

    @patch("analytics.tbank_cash_import.reconcile_tbank_cash")
    def test_rejects_non_integer_money_before_reading_orders(self, reconcile):
        self.write_manifest(fee_files=["fees.csv"])
        for amount in ("3.01", "-3", "3e2"):
            with self.subTest(amount=amount):
                (self.root / "fees.csv").write_text(
                    self.header + f"fee-1,{self.order_id},1,registry-a,RUB,{amount}\n", encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "integer kopecks"):
                    load_tbank_cash_statement(self.connection, self.manifest)
        reconcile.assert_not_called()

    def test_manifest_cannot_read_files_outside_its_directory(self):
        outside = self.root.parent / "outside-tbank-fees.csv"
        outside.write_text(
            self.header + f"fee-1,{self.order_id},1,registry-a,RUB,301\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        self.write_manifest(fee_files=["../outside-tbank-fees.csv"])
        with self.assertRaisesRegex(ValueError, "inside the manifest directory"):
            load_tbank_cash_statement(self.connection, self.manifest)

        target = self.root.parent / "outside-tbank-symlink.csv"
        target.write_text(
            self.header + f"fee-2,{self.order_id},2,registry-b,RUB,400\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: target.unlink(missing_ok=True))
        link = self.root / "linked-fees.csv"
        link.symlink_to(target)
        self.write_manifest(fee_files=["linked-fees.csv"])
        with self.assertRaisesRegex(ValueError, "inside the manifest directory"):
            load_tbank_cash_statement(self.connection, self.manifest)

    def test_manifest_rejects_unknown_or_repeated_fields(self):
        self.write_manifest(verified_fee_ids=[])
        with self.assertRaisesRegex(ValueError, "manifest fields"):
            load_tbank_cash_statement(self.connection, self.manifest)
        self.manifest.write_text('{"order_ids": [], "order_ids": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON manifest key"):
            load_tbank_cash_statement(self.connection, self.manifest)
