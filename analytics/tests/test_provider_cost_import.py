import unittest
from datetime import date
from decimal import Decimal

from analytics.provider_cost_import import parse_provider_cost_csv


HEADER = "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document"
BASE = HEADER + "\nkie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05T12:00:00Z,invoice-2026-12.csv"


class ProviderCostImportTests(unittest.TestCase):
    def test_imports_auditable_row_without_inventing_fx(self):
        rows = parse_provider_cost_csv(BASE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "kie")
        self.assertEqual(rows[0]["model"], "Seedance 2.5")
        self.assertEqual(rows[0]["generation_ref"], "task-123")
        self.assertEqual(rows[0]["amount"], Decimal("1.25"))
        self.assertEqual(rows[0]["fx_status"], "pending")
        self.assertIsNone(rows[0]["amount_rub"])

    def test_converts_only_with_complete_fx_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05T12:00:00Z,invoice-2026-12.csv,90,2026-12-05,invoice FX"
        row = parse_provider_cost_csv(csv_text)[0]
        self.assertEqual(row["fx_status"], "converted")
        self.assertEqual(row["amount_rub"], Decimal("112.50"))
        self.assertEqual(row["rate_date"], date(2026, 12, 5))

    def test_rejects_partial_fx_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,invoice.csv,90,,"
        with self.assertRaisesRegex(ValueError, "Incomplete FX evidence"):
            parse_provider_cost_csv(csv_text)

    def test_rejects_duplicate_invoice_line_ids(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_provider_cost_csv(BASE + "\n" + BASE.split("\n", 1)[1])

    def test_rejects_missing_document_or_generation_reference(self):
        for row in (
            "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,",
            "kie-001,kie,Seedance 2.5,,1.25,USD,2026-12-05,invoice.csv",
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_provider_cost_csv(HEADER + "\n" + row)

    def test_rejects_invalid_amount_currency_and_date(self):
        for changes in (
            "kie-001,kie,Seedance 2.5,task-123,-1,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,NaN,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,1,US,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,1,USD,not-a-date,invoice.csv",
        ):
            with self.subTest(row=changes), self.assertRaises(ValueError):
                parse_provider_cost_csv(HEADER + "\n" + changes)

    def test_rejects_missing_columns_and_duplicate_headers(self):
        with self.assertRaises(ValueError):
            parse_provider_cost_csv("entry_id,provider\n1,kie")
        with self.assertRaisesRegex(ValueError, "Duplicate CSV column"):
            parse_provider_cost_csv(HEADER + ",amount\n" + BASE.split("\n", 1)[1] + ",1")


    def test_rejects_rows_with_extra_columns(self):
        with self.assertRaisesRegex(ValueError, "Too many CSV fields"):
            parse_provider_cost_csv(BASE + ",unexpected")


if __name__ == "__main__":
    unittest.main()
