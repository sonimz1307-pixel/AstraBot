import unittest
from datetime import date
from decimal import Decimal

from analytics.payment_fee_import import parse_payment_fee_csv, summarize_payment_fees

HEADER = "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document"
ROW = "fee-001,pay-001,main,0.35,RUB,2026-12-05T12:00:00Z,monthly-fees.csv"


class PaymentFeeImportTests(unittest.TestCase):
    def test_imports_fee_and_keeps_fx_pending_when_missing(self):
        rows = parse_payment_fee_csv(HEADER + "\n" + ROW)
        self.assertEqual(rows[0]["amount"], Decimal("0.35"))
        self.assertEqual(rows[0]["payment_id"], "pay-001")
        self.assertEqual(rows[0]["fx_status"], "pending")
        self.assertIsNone(rows[0]["amount_rub"])

    def test_converts_with_complete_rate_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + ROW + ",1,2026-12-05,processor fee statement"
        row = parse_payment_fee_csv(csv_text)[0]
        self.assertEqual(row["amount_rub"], Decimal("0.35"))
        self.assertEqual(row["fx_status"], "converted")

    def test_rejects_duplicate_fee_ids(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_payment_fee_csv(HEADER + "\n" + ROW + "\n" + ROW)

    def test_rejects_partial_fx_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + ROW + ",1,,"
        with self.assertRaisesRegex(ValueError, "Incomplete FX"):
            parse_payment_fee_csv(csv_text)

    def test_rejects_invalid_amount_currency_and_date(self):
        for row in (
            "fee-1,pay-1,main,-1,RUB,2026-12-05,statement.csv",
            "fee-1,pay-1,main,NaN,RUB,2026-12-05,statement.csv",
            "fee-1,pay-1,main,1,US,2026-12-05,statement.csv",
            "fee-1,pay-1,main,1,RUB,not-a-date,statement.csv",
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_payment_fee_csv(HEADER + "\n" + row)

    def test_date_only_charged_at_remains_calendar_date(self):
        rows = parse_payment_fee_csv(
            HEADER + "\\n" + ROW.replace("2026-12-05T12:00:00Z", "2026-12-05")
        )
        self.assertIs(type(rows[0]["charged_at"]), date)
        self.assertEqual(rows[0]["charged_at"], date(2026, 12, 5))

    def test_timestamp_charged_at_requires_timezone(self):
        row = ROW.replace("2026-12-05T12:00:00Z", "2026-12-05T12:00:00")
        with self.assertRaisesRegex(ValueError, "timestamps require a timezone"):
            parse_payment_fee_csv(HEADER + "\\n" + row)

    def test_rejects_missing_payment_and_document_references(self):
        for row in (
            "fee-1,,main,1,RUB,2026-12-05,statement.csv",
            "fee-1,pay-1,main,1,RUB,2026-12-05,",
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_payment_fee_csv(HEADER + "\n" + row)

    def test_summarizes_fees_by_shop(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + ROW + ",1,2026-12-05,statement\n" + "fee-002,pay-002,secondary,2.00,USD,2026-12-05,monthly.csv,90,2026-12-05,statement"
        rows = parse_payment_fee_csv(csv_text)
        summary = summarize_payment_fees(rows)
        self.assertEqual(summary["total_rub"], Decimal("180.35"))
        self.assertEqual(summary["fee_count"], 2)
        self.assertEqual(len(summary["by_shop"]), 2)

    def test_missing_fx_keeps_total_unknown(self):
        rows = parse_payment_fee_csv(HEADER + "\n" + ROW)
        summary = summarize_payment_fees(rows)
        self.assertIsNone(summary["total_rub"])
        self.assertEqual(summary["missing_fee_ids"], ["fee-001"])

    def test_reconciles_fee_to_payment_reference(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        fees = parse_payment_fee_csv(HEADER + "\n" + ROW)
        payments = [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}]
        result = reconcile_payment_fees(fees, payments)
        self.assertTrue(result["is_reconciled"])
        self.assertFalse(result["is_financially_complete"])
        self.assertFalse(result["fx_complete"])
        self.assertEqual(result["matched_fee_count"], 1)
        self.assertEqual(result["by_payment"][0]["payment_id"], "pay-001")

    def test_reports_orphan_fee_without_inventing_a_match(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        fees = parse_payment_fee_csv(HEADER + "\n" + ROW)
        result = reconcile_payment_fees(fees, [])
        self.assertFalse(result["is_reconciled"])
        self.assertEqual(result["orphan_fee_ids"], ["fee-001"])
        self.assertEqual(result["matched_fee_count"], 0)

    def test_reports_shop_and_currency_mismatches(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        fees = parse_payment_fee_csv(HEADER + "\n" + ROW)
        payments = [{"payment_id": "pay-001", "shop_account": "other", "currency": "USD"}]
        result = reconcile_payment_fees(fees, payments)
        self.assertFalse(result["is_reconciled"])
        self.assertEqual(
            result["mismatches"][0]["reasons"],
            ["shop_account_mismatch", "currency_mismatch"],
        )

    def test_rejects_duplicate_payment_evidence(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        fees = parse_payment_fee_csv(HEADER + "\n" + ROW)
        payment = {"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}
        with self.assertRaisesRegex(ValueError, "Duplicate payment_id"):
            reconcile_payment_fees(fees, [payment, payment])

    def test_reconciles_and_aggregates_multiple_fee_lines_for_one_payment(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        header = HEADER + ",rate_to_rub,rate_date,rate_source"
        rows = parse_payment_fee_csv(
            header + "\n"
            + ROW + ",1,2026-12-05,processor statement\n"
            + "fee-002,pay-001,main,0.65,RUB,2026-12-05T12:01:00Z,monthly-fees.csv,1,2026-12-05,processor statement"
        )
        result = reconcile_payment_fees(
            rows,
            [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}],
        )
        payment = result["by_payment"][0]
        self.assertTrue(result["is_reconciled"])
        self.assertTrue(result["is_financially_complete"])
        self.assertTrue(result["fx_complete"])
        self.assertEqual(payment["fee_count"], 2)
        self.assertEqual(payment["fee_amount"], Decimal("1.00"))
        self.assertEqual(payment["fee_amount_rub"], Decimal("1.00"))
        self.assertTrue(payment["fx_complete"])

    def test_currency_comparison_is_case_insensitive_for_fee_rows(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        header = HEADER + ",rate_to_rub,rate_date,rate_source"
        lower_currency_row = "fee-003,pay-001,main,0.35,rub,2026-12-05T12:00:00Z,monthly.csv,1,2026-12-05,processor statement"
        rows = parse_payment_fee_csv(header + "\n" + lower_currency_row)
        result = reconcile_payment_fees(
            rows,
            [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}],
        )
        self.assertTrue(result["is_reconciled"])
        self.assertTrue(result["is_financially_complete"])
        self.assertEqual(result["by_payment"][0]["fee_amount_rub"], Decimal("0.35"))

    def test_payment_fee_total_stays_unknown_if_any_matched_line_lacks_fx(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        rows = parse_payment_fee_csv(HEADER + "\n" + ROW)
        result = reconcile_payment_fees(
            rows,
            [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}],
        )
        payment = result["by_payment"][0]
        self.assertFalse(payment["fx_complete"])
        self.assertIsNone(payment["fee_amount_rub"])
        self.assertEqual(payment["missing_fx_fee_ids"], ["fee-001"])

    def test_missing_payment_fee_rows_block_financial_completeness(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        payments = [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"},
                    {"payment_id": "pay-002", "shop_account": "main", "currency": "RUB"}]
        fees = parse_payment_fee_csv(
            HEADER + ",rate_to_rub,rate_date,rate_source\n"
            + ROW + ",1,2026-12-05,statement"
        )
        for rows, missing in ((fees, ["pay-002"]), ([], ["pay-001", "pay-002"])):
            with self.subTest(missing=missing):
                result = reconcile_payment_fees(rows, payments)
                self.assertTrue(result["is_reconciled"])
                self.assertFalse(result["is_financially_complete"])
                self.assertEqual(result["missing_payment_ids"], missing)

    def test_explicit_zero_fee_is_valid_evidence(self):
        from analytics.payment_fee_import import reconcile_payment_fees
        fees = parse_payment_fee_csv(
            HEADER + ",rate_to_rub,rate_date,rate_source\n"
            + ROW.replace(",0.35,", ",0,") + ",1,2026-12-05,statement"
        )
        result = reconcile_payment_fees(
            fees, [{"payment_id": "pay-001", "shop_account": "main", "currency": "RUB"}]
        )
        self.assertTrue(result["is_financially_complete"])
        self.assertEqual(result["missing_payment_ids"], [])
        self.assertEqual(result["by_payment"][0]["fee_amount_rub"], Decimal("0.00"))

    def test_verified_empty_export_is_zero(self):
        summary = summarize_payment_fees([])
        self.assertEqual(summary["total_rub"], Decimal("0.00"))
        self.assertEqual(summary["fee_count"], 0)

    def test_rejects_duplicate_ids_in_summary(self):
        rows = parse_payment_fee_csv(HEADER + "\n" + ROW)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            summarize_payment_fees(rows + rows)


if __name__ == "__main__":
    unittest.main()
