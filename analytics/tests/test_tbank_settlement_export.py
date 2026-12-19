import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from analytics.tbank_settlement_export import load_tbank_settlement_debits, parse_tbank_settlement_debits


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
