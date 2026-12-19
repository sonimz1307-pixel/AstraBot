import base64
import hashlib
import json
import os
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from analytics.tbank_settlement_export import (
    load_authenticated_tbank_settlement_debits,
    load_tbank_settlement_debits,
    parse_tbank_settlement_debits,
)


class TBankSettlementExportTests(unittest.TestCase):
    order_id = "00000000-0000-4000-8000-000000000001"
    header = (
        "Номер заказа;Payment ID;Дата перечисления;Сумма операции (руб.);Комиссия Банка (руб.);"
        "Комиссия за фискализацию/услуги Агента ТСП (руб.);К перечислению (руб.);Тип операции;Номер карты"
    )

    def row(self, *, operation="Debit", transfer="96,01", bank_id="41001"):
        return f"nbx-{self.order_id.replace('-', '')};{bank_id};04.06.2026;100.01;3.75;0.25;{transfer};{operation};masked"

    def register(self, *rows):
        return ("registry;date;merchant;test shop;reference\r\n" + self.header + "\r\n"
                + "\r\n".join(rows) + "\r\n").encode("cp1251")

    def test_reads_windows_1251_and_ignores_merchant_and_card_columns(self):
        payment = parse_tbank_settlement_debits(self.register(self.row()))[self.order_id]
        self.assertEqual(payment, dict(bank_payment_id="41001", transfer_date=date(2026, 6, 4),
                                       gross_receipts_rub=Decimal("100.01"), bank_fees_rub=Decimal("3.75"),
                                       fiscalization_agent_fees_rub=Decimal("0.25"), listed_transfer_rub=Decimal("96.01")))
        utf8 = (self.header + "\n" + self.row()).encode("utf-8-sig")
        self.assertEqual(parse_tbank_settlement_debits(utf8)[self.order_id], payment)

    def detailed_register(self, *, vat="0.55"):
        header = (
            "Номер заказа;Номер транзакции;Дата перечисления;Сумма операции(руб.);"
            "Комиссия Банка(руб.);НДС (руб.);Комиссия за фискализацию (руб.);"
            "К перечислению(руб.);Тип операции"
        )
        order = self.order_id.replace("-", "")
        return (header + f"\nnbx-{order};41001;2026-06-04;100;3.2;{vat};0.25;96;Debit\n").encode("utf-8-sig")

    def test_reads_detailed_register_and_folds_vat_into_bank_fee(self):
        row = parse_tbank_settlement_debits(self.detailed_register())[self.order_id]
        self.assertEqual(row["bank_payment_id"], "41001")
        self.assertEqual(row["transfer_date"], date(2026, 6, 4))
        self.assertEqual(row["gross_receipts_rub"], Decimal("100.00"))
        self.assertEqual(row["bank_fees_rub"], Decimal("3.75"))
        self.assertEqual(row["listed_transfer_rub"], Decimal("96.00"))

    def test_rejects_detailed_register_when_vat_does_not_balance(self):
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            parse_tbank_settlement_debits(self.detailed_register(vat="0"))

    def test_rejects_unverified_operation_types_and_wrong_transfers(self):
        with self.assertRaisesRegex(ValueError, "unsupported operation type"):
            parse_tbank_settlement_debits(self.register(self.row(), self.row(operation="Credit")))
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            parse_tbank_settlement_debits(self.register(self.row(transfer="96.00")))

    def test_signed_manifest_authenticates_exact_tbank_register_bytes(self):
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        content = self.register(self.row())
        documents = {"bank-december.csv": content}
        manifest = {
            "manifest_id": "tbank-december-2026", "version": 1,
            "source_kind": "tbank_settlement", "source_system": "tbank-business-export",
            "source_account_id": "nabex-settlement-account",
            "period_start": "2026-06-01", "period_end_exclusive": "2026-07-01",
            "issued_at": "2026-06-05T10:00:00Z", "signing_key_id": "tbank-export-key",
            "documents": [{
                "source_document": "bank-december.csv",
                "content_sha256": hashlib.sha256(content).hexdigest(),
                "entry_count": 1, "totals_by_currency": {"RUB": "100.01"},
            }],
        }
        payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        manifest["signature"] = base64.b64encode(private.sign(payload)).decode("ascii")
        registry = {"tbank-export-key": base64.b64encode(public).decode("ascii")}
        connection = Mock()
        with patch.dict(os.environ, {"NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": json.dumps(registry)}), patch(
            "analytics.tbank_settlement_export._read_verified_tbank_orders",
            return_value={self.order_id: {"bank_payment_id": "41001", "amount_kopecks": 10001}},
        ):
            result = load_authenticated_tbank_settlement_debits(
                connection, documents, manifest=manifest,
                source_system="tbank-business-export", account_id="nabex-settlement-account",
                period_start="2026-06-01", period_end="2026-07-01",
            )
        self.assertTrue(result["source_authenticity_verified"])
        self.assertTrue(result["source_coverage_verified"])
        self.assertEqual(result["verification_status"], "signed_manifest_verified_staging_only")
        self.assertFalse(result["release_eligible"])
        self.assertFalse(result["coverage"]["source_scope_authority_verified"])
        self.assertEqual(result["payment_count"], 1)

    def test_signed_tbank_manifest_hash_mismatch_blocks_billing_lookup(self):
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        content = self.register(self.row())
        manifest = {
            "manifest_id": "tbank-december-2026", "version": 1,
            "source_kind": "tbank_settlement", "source_system": "tbank-business-export",
            "source_account_id": "nabex-settlement-account",
            "period_start": "2026-06-01", "period_end_exclusive": "2026-07-01",
            "issued_at": "2026-06-05T10:00:00Z", "signing_key_id": "tbank-export-key",
            "documents": [{
                "source_document": "bank-december.csv",
                "content_sha256": hashlib.sha256(b"tampered").hexdigest(),
                "entry_count": 1, "totals_by_currency": {"RUB": "100.01"},
            }],
        }
        payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        manifest["signature"] = base64.b64encode(private.sign(payload)).decode("ascii")
        registry = {"tbank-export-key": base64.b64encode(public).decode("ascii")}
        connection = Mock()
        with patch.dict(os.environ, {"NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": json.dumps(registry)}), self.assertRaisesRegex(ValueError, "hash mismatch"):
            load_authenticated_tbank_settlement_debits(
                connection, {"bank-december.csv": content}, manifest=manifest,
                source_system="tbank-business-export", account_id="nabex-settlement-account",
                period_start="2026-06-01", period_end="2026-07-01",
            )
        connection.execute.assert_not_called()

    @patch("analytics.tbank_settlement_export._read_verified_tbank_orders")
    def test_import_verifies_nabex_order_and_rejects_overlapping_files(self, orders):
        orders.return_value = {self.order_id: dict(bank_payment_id="41001", amount_kopecks=10001)}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.csv"
            path.write_bytes(self.register(self.row()))
            result = load_tbank_settlement_debits(None, [path])
            self.assertEqual(result["listed_transfer_rub"], Decimal("96.01"))
            self.assertEqual(result["by_transfer_date"][0]["transfer_date"], "2026-06-04")
            self.assertFalse(result["source_authenticity_verified"])
            self.assertFalse(result["source_coverage_verified"])
            self.assertEqual(result["verification_status"], "unsigned_original_register")
            orders.assert_called_once_with(None, [self.order_id])
            with self.assertRaisesRegex(ValueError, "Duplicate NABEX order across"):
                load_tbank_settlement_debits(None, [path, path])
            path.write_bytes(self.register(self.row(bank_id="41002")))
            with self.assertRaisesRegex(ValueError, "disagrees with the verified NABEX order"):
                load_tbank_settlement_debits(None, [path])
