import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal

from analytics.calendar_cash_import import load_calendar_cash_statement


class CalendarCashImportTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.manifest_path = self.folder / "manifest.json"
        self.period = dict(start="2026-04-01", end="2026-05-01")

    def source(self, *files):
        rows = []
        for filename in files:
            with (self.folder / filename).open(encoding="utf-8-sig", newline="") as stream:
                rows.extend(csv.DictReader(stream))
        total = sum((Decimal(row["amount_rub"]) for row in rows), Decimal("0.00"))
        return dict(coverage_start="2026-03-01", coverage_end="2026-05-01",
                    source_ref="verified-test-settlement", files=list(files),
                    control_entry_count=len(rows), control_total_rub=str(total))

    def write_manifest(self, manifest):
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def write_payout_bundle(self, amount="72.50"):
        folder = self.folder / "yookassa"
        folder.mkdir()
        files = {
            "payments.csv": (
                "РЕЕСТР ПЛАТЕЖЕЙ ПО ДОГОВОРУ ТЕСТ.3 (123456)\nДата платежей: 2026-03-31\n"
                "Идентификатор платежа;Сумма платежа;Валюта платежа;Сумма за вычетом комиссии и НДС;Время платежа\n"
                "payout-payment;100.00;RUB;97.50;31.03.2026 22:00:00\n"
                "Сумма принятых платежей: 100.00 RUB\nСумма принятых платежей за вычетом комиссии и НДС: 97.50 RUB\n"
                "Число платежей: 1\n"
            ),
            "refunds.csv": (
                "РЕЕСТР ВОЗВРАТОВ ПО ДОГОВОРУ ТЕСТ.3 (123456)\nДата возвратов: 2026-03-31\n"
                "Идентификатор возврата;Идентификатор платежа;Сумма возврата;Валюта возврата;Время возврата\n"
                "payout-refund;older-payment;25.00;RUB;31.03.2026 22:10:00\n"
                "Сумма возвратов: 25.00 RUB\nЧисло возвратов: 1\n"
            ),
            "allocation.csv": (
                "shop_id,payout_id,source_ref,kind,operation_id\n"
                "123456,test-payout,verified-payout-detail,payment,payout-payment\n"
                "123456,test-payout,verified-payout-detail,refund,payout-refund\n"
            ),
            "bank.csv": (
                "shop_id,payout_id,source_ref,bank_entry_id,amount_rub,posted_at\n"
                f"123456,test-payout,verified-bank-statement,bank:test:1,{amount},2026-03-31T21:15:00Z\n"
            ),
        }
        for filename, content in files.items():
            (folder / filename).write_text(content, encoding="utf-8-sig")
        manifest_path = folder / "payouts.json"
        manifest_path.write_text(json.dumps({
            "registries": [dict(file=f"{kind}.csv", kind=kind, shop_id="123456")
                           for kind in ("payments", "refunds")],
            "allocations_file": "allocation.csv",
            "bank_postings_file": "bank.csv",
            "coverage": {
                "receipts": dict(coverage_start="2026-04-01", coverage_end="2026-05-01",
                                 source_ref="verified-payout-coverage", control_entry_count=1,
                                 control_total_rub="100.00"),
                "payment_fees": dict(coverage_start="2026-04-01", coverage_end="2026-05-01",
                                     source_ref="verified-payout-coverage", control_entry_count=1,
                                     control_total_rub="2.50"),
                "cash_refunds": dict(coverage_start="2026-04-01", coverage_end="2026-05-01",
                                     source_ref="verified-payout-coverage", control_entry_count=1,
                                     control_total_rub="25.00"),
            },
        }), encoding="utf-8")
        return manifest_path

    def test_command_combines_csv_files_and_preserves_decimal_money(self):
        (self.folder / "exports").mkdir()
        (self.folder / "exports" / "receipts.csv").write_text(
            "event_id,amount_rub,posted_at\n"
            "yookassa:receipt:previous,9.00,2026-03-31T20:59:59Z\n"
            "yookassa:receipt:old-shop,100.10,2026-03-31T21:00:00Z\n",
            encoding="utf-8-sig",
        )
        (self.folder / "second-shop.csv").write_text(
            "posted_date_msk,event_id,amount_rub\n2026-04-02,yookassa:receipt:new-shop,20.05\n",
            encoding="utf-8",
        )
        (self.folder / "refunds.csv").write_text(
            "event_id,amount_rub,posted_at,posted_date_msk\n"
            "yookassa:refund:previous,25.00,,2026-04-01\n",
            encoding="utf-8",
        )
        (self.folder / "empty.csv").write_text("event_id,amount_rub,posted_at\n", encoding="utf-8")
        self.write_manifest({
            "receipts": self.source("exports/receipts.csv", "second-shop.csv"),
            "cash_refunds": self.source("refunds.csv"),
            "payment_fees": self.source("empty.csv"),
            "provider_costs": self.source("empty.csv"),
            "operating_expenses": self.source("empty.csv"),
            "taxes": self.source("empty.csv"),
        })
        completed = subprocess.run(
            [sys.executable, "-m", "analytics.calendar_cash_import", "--manifest", str(self.manifest_path),
             "--start", self.period["start"], "--end", self.period["end"]],
            check=True, capture_output=True, text=True,
        )
        result = json.loads(completed.stdout)
        self.assertEqual(result["receipts"], "120.15")
        self.assertEqual(result["cash_refunds"], "25.00")
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(result["profit_verification_status"], "not_authenticated")
        self.assertEqual(result["missing"], [])

    def test_duplicate_rows_across_files_reach_calendar_duplicate_check(self):
        content = "event_id,amount_rub,posted_date_msk\nyookassa:receipt:1,15,2026-04-01\n"
        for filename in ("one.csv", "two.csv"):
            (self.folder / filename).write_text(content, encoding="utf-8")
        self.write_manifest({"receipts": self.source("one.csv", "two.csv")})
        with self.assertRaisesRegex(ValueError, "Duplicate settlement event"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

    def test_calendar_manifest_cannot_reuse_one_file_for_multiple_entries(self):
        (self.folder / "receipts.csv").write_text(
            "event_id,amount_rub,posted_date_msk\\nreceipt:1,10.00,2026-04-03\\n",
            encoding="utf-8",
        )
        self.write_manifest({
            "receipts": dict(
                coverage_start="2026-03-01", coverage_end="2026-05-01",
                source_ref="test", files=["receipts.csv", "./receipts.csv"],
                control_entry_count=1, control_total_rub="10.00",
            )
        })
        with self.assertRaisesRegex(ValueError, "cannot be reused"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

    def test_yookassa_manifest_cannot_reuse_registry_as_another_source(self):
        payouts = self.write_payout_bundle()
        manifest = json.loads(payouts.read_text(encoding="utf-8"))
        manifest["registries"].append(dict(file="payments.csv", kind="payments", shop_id="123456"))
        payouts.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cannot be reused"):
            load_calendar_cash_statement(**self.period, yookassa_manifest_path=payouts)

    def test_calendar_manifest_cannot_read_files_outside_its_directory(self):
        outside = self.folder.parent / (self.folder.name + "-outside.csv")
        outside.write_text(
            "event_id,amount_rub,posted_date_msk\\nbank:1,10.00,2026-04-03\\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        self.write_manifest({
            "receipts": dict(
                coverage_start="2026-03-01", coverage_end="2026-05-01",
                source_ref="untrusted", files=["../" + outside.name],
                control_entry_count=1, control_total_rub="10.00",
            )
        })
        with self.assertRaisesRegex(ValueError, "escapes its manifest directory"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

    def test_yookassa_manifest_cannot_read_allocations_outside_its_directory(self):
        payouts = self.write_payout_bundle()
        outside = self.folder / "outside-allocation.csv"
        outside.write_text(
            "shop_id,payout_id,source_ref,kind,operation_id\\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        manifest = json.loads(payouts.read_text(encoding="utf-8"))
        manifest["allocations_file"] = "../outside-allocation.csv"
        payouts.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "escapes its manifest directory"):
            load_calendar_cash_statement(**self.period, yookassa_manifest_path=payouts)

    def test_malformed_csv_row_and_duplicate_manifest_keys_are_rejected(self):
        (self.folder / "invalid.csv").write_text(
            "event_id,amount_rub,posted_at,posted_date_msk\n"
            "yookassa:receipt:1,15,2026-04-01T10:00:00Z,2026-04-01\n",
            encoding="utf-8",
        )
        self.write_manifest({"receipts": self.source("invalid.csv")})
        with self.assertRaisesRegex(ValueError, "invalid.csv:2: expected event ID, amount and one posting date"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

        self.manifest_path.write_text('{"receipts": {}, "receipts": {}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON manifest key: receipts"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

    def test_command_builds_calendar_report_from_bank_payouts_and_other_exports(self):
        payouts = self.write_payout_bundle()
        for name, amount in (("provider", "10.00"), ("expenses", "2.00"), ("tax", "1.00")):
            (self.folder / f"{name}.csv").write_text(
                f"event_id,amount_rub,posted_date_msk\nbank:{name}:1,{amount},2026-04-03\n", encoding="utf-8",
            )
        self.write_manifest({
            "provider_costs": self.source("provider.csv"),
            "operating_expenses": self.source("expenses.csv"),
            "taxes": self.source("tax.csv"),
        })
        completed = subprocess.run(
            [sys.executable, "-m", "analytics.calendar_cash_import", "--manifest", str(self.manifest_path),
             "--yookassa-payouts", str(payouts), "--start", self.period["start"], "--end", self.period["end"]],
            check=True, capture_output=True, text=True,
        )
        result = json.loads(completed.stdout)
        self.assertEqual(result["receipts"], "100.00")
        self.assertEqual(result["cash_refunds"], "25.00")
        self.assertEqual(result["payment_fees"], "2.50")
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(result["profit_verification_status"], "not_authenticated")
        self.assertEqual(result["missing"], [])

    def test_yookassa_coverage_requires_independent_control_totals(self):
        payouts = self.write_payout_bundle()
        manifest = json.loads(payouts.read_text(encoding="utf-8"))
        manifest["coverage"]["receipts"].pop("control_total_rub")
        payouts.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "coverage dates, source_ref and files|coverage dates and source_ref"):
            load_calendar_cash_statement(**self.period, yookassa_manifest_path=payouts)

    def test_wrong_bank_amount_stops_report_and_overlapping_sources_are_rejected(self):
        payouts = self.write_payout_bundle(amount="72.51")
        with self.assertRaisesRegex(ValueError, "Bank posting amount disagrees"):
            load_calendar_cash_statement(**self.period, yookassa_manifest_path=payouts)

        bank = payouts.parent / "bank.csv"
        bank.write_text(bank.read_text(encoding="utf-8-sig").replace("72.51", "72.50"), encoding="utf-8")
        (self.folder / "duplicate-category.csv").write_text("event_id,amount_rub,posted_at\n", encoding="utf-8")
        self.write_manifest({"receipts": self.source("duplicate-category.csv")})
        with self.assertRaisesRegex(ValueError, "category cannot be loaded from both manifests"):
            load_calendar_cash_statement(self.manifest_path, **self.period, yookassa_manifest_path=payouts)
