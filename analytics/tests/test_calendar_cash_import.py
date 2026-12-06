import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from analytics.calendar_cash_import import load_calendar_cash_statement


class CalendarCashImportTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.manifest_path = self.folder / "manifest.json"
        self.period = dict(start="2026-04-01", end="2026-05-01")

    def source(self, *files):
        return dict(coverage_start="2026-03-01", coverage_end="2026-05-01",
                    source_ref="verified-test-settlement", files=list(files))

    def write_manifest(self, manifest):
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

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
        self.assertEqual(result["cash_surplus_after_tax"], "95.15")
        self.assertEqual(result["missing"], [])

    def test_duplicate_rows_across_files_reach_calendar_duplicate_check(self):
        content = "event_id,amount_rub,posted_date_msk\nyookassa:receipt:1,15,2026-04-01\n"
        for filename in ("one.csv", "two.csv"):
            (self.folder / filename).write_text(content, encoding="utf-8")
        self.write_manifest({"receipts": self.source("one.csv", "two.csv")})
        with self.assertRaisesRegex(ValueError, "Duplicate settlement event"):
            load_calendar_cash_statement(self.manifest_path, **self.period)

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
