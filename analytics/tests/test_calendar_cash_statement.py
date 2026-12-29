import unittest
from decimal import Decimal

from analytics.calendar_cash_statement import calendar_cash_statement


def _source(*entries, start="2026-03-01", end="2026-05-02", source_ref="verified-settlement-export"):
    return dict(
        coverage_start=start,
        coverage_end=end,
        source_ref=source_ref,
        entries=entries,
        # Test fixture stands in for control values supplied by the independent export.
        control_entry_count=len(entries),
        control_total_rub=sum((Decimal(str(entry["amount_rub"])) for entry in entries), Decimal("0.00")),
    )


class CalendarCashStatementTests(unittest.TestCase):
    def test_receipt_refund_and_cost_follow_separate_moscow_posting_dates(self):
        sources = {
            "receipts": _source(
                dict(event_id="yookassa:receipt:1", amount_rub="100", posted_at="2026-03-31T20:59:59Z"),
                dict(event_id="yookassa:receipt:2", amount_rub="50", posted_at="2026-04-30T21:00:00Z"),
            ),
            "cash_refunds": _source(
                dict(event_id="yookassa:refund:1", amount_rub="25", posted_at="2026-03-31T21:00:00Z"),
            ),
            "payment_fees": _source(
                dict(event_id="yookassa:fee:1", amount_rub="5", posted_date_msk="2026-04-01"),
            ),
            "provider_costs": _source(
                dict(event_id="kie:settlement:1", amount_rub="20", posted_at="2026-04-01T22:00:00+05:00",
                     incurred_at="2026-03-31"),
            ),
            "operating_expenses": _source(source_ref="operating-export"),
            "taxes": _source(source_ref="tax-export"),
        }
        march = calendar_cash_statement(start="2026-03-01", end="2026-04-01", sources=sources)
        self.assertEqual(march["receipts"], Decimal("100.00"))
        self.assertEqual(march["cash_refunds"], Decimal("0.00"))
        self.assertIsNone(march["cash_surplus_after_tax"])
        self.assertIsNone(march["cash_margin_pct"])
        self.assertEqual(march["profit_verification_status"], "not_authenticated")

        april = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources=sources)
        self.assertEqual(april["timezone"], "Europe/Moscow")
        self.assertEqual(april["receipts"], Decimal("0.00"))
        self.assertEqual(april["cash_refunds"], Decimal("25.00"))
        self.assertEqual(april["net_receipts"], Decimal("-25.00"))
        self.assertEqual(april["provider_costs"], Decimal("20.00"))
        self.assertIsNone(april["cash_surplus_after_tax"])
        self.assertEqual(april["profit_verification_status"], "not_authenticated")
        self.assertIsNone(april["cash_margin_pct"])

    def test_caller_supplied_source_reference_and_control_totals_do_not_authenticate_profit(self):
        sources = {
            "receipts": _source(dict(event_id="bank:receipt:1", amount_rub="100",
                                     posted_date_msk="2026-04-05"),
                                source_ref="pretend-signed-source"),
            "cash_refunds": _source(source_ref="pretend-refund-source"),
            "payment_fees": _source(source_ref="pretend-fee-source"),
            "provider_costs": _source(source_ref="pretend-provider-source"),
            "operating_expenses": _source(source_ref="pretend-expense-source"),
            "taxes": _source(source_ref="pretend-tax-source"),
        }
        result = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources=sources)
        self.assertEqual(result["receipts"], Decimal("100.00"))
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertIsNone(result["cash_margin_pct"])
        self.assertEqual(result["profit_verification_status"], "not_authenticated")

    def test_matching_caller_control_totals_are_not_reported_as_verified_coverage(self):
        source = _source(
            dict(event_id="bank:receipt:1", amount_rub="12.50", posted_date_msk="2026-04-05"),
        )
        result = calendar_cash_statement(
            start="2026-04-01", end="2026-05-01", sources={"receipts": source},
        )
        coverage = result["coverage"]["receipts"]
        self.assertTrue(coverage["controls_match"])
        self.assertFalse(coverage["complete"])
        self.assertFalse(coverage["source_authenticity_verified"])
        self.assertFalse(coverage["source_coverage_verified"])
        self.assertEqual(coverage["verification_status"], "unsigned_control_totals_only")
        # Component amounts remain visible for diagnostics, not authenticated reporting.
        self.assertEqual(result["receipts"], Decimal("12.50"))
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_partial_or_missing_coverage_cannot_be_used_as_zero(self):
        result = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
            "receipts": _source(),
            "cash_refunds": _source(end="2026-04-30", source_ref="refund-export"),
        })
        self.assertEqual(result["receipts"], Decimal("0.00"))
        self.assertIsNone(result["cash_refunds"])
        self.assertIsNone(result["payment_fees"])
        self.assertFalse(result["coverage"]["cash_refunds"]["complete"])
        self.assertTrue(result["coverage"]["receipts"]["controls_match"])
        self.assertFalse(result["coverage"]["receipts"]["complete"])
        self.assertFalse(result["coverage"]["receipts"]["source_authenticity_verified"])
        self.assertFalse(result["coverage"]["receipts"]["source_coverage_verified"])
        self.assertEqual(result["coverage"]["receipts"]["verification_status"],
                         "unsigned_control_totals_only")
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_duplicate_settlement_event_across_categories_is_rejected(self):
        entry = dict(event_id="bank:settlement:1", amount_rub="7", posted_date_msk="2026-04-05")
        with self.assertRaisesRegex(ValueError, "Duplicate settlement event"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
                "operating_expenses": _source(entry),
                "taxes": _source(entry, source_ref="tax-export"),
            })

    def test_naive_dates_and_rows_outside_export_coverage_are_rejected(self):
        naive = dict(event_id="bank:expense:1", amount_rub="7", posted_at="2026-04-05T12:00:00")
        with self.assertRaisesRegex(ValueError, "timezone-aware posting timestamp"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
                "operating_expenses": _source(naive),
            })
        outside = dict(event_id="bank:expense:2", amount_rub="7", posted_at="2026-04-30T21:00:00Z")
        with self.assertRaisesRegex(ValueError, "outside its declared source coverage"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
                "operating_expenses": _source(outside, start="2026-04-01", end="2026-05-01"),
            })

    def test_missing_independent_control_manifest_is_rejected(self):
        source = _source(dict(event_id="bank:1", amount_rub="7", posted_date_msk="2026-04-05"))
        source.pop("control_entry_count")
        with self.assertRaisesRegex(ValueError, "control_entry_count"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={"receipts": source})

    def test_row_count_mismatch_blocks_category_total(self):
        source = _source(dict(event_id="bank:1", amount_rub="7", posted_date_msk="2026-04-05"))
        source["control_entry_count"] = 2
        with self.assertRaisesRegex(ValueError, "independent source control"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={"receipts": source})

    def test_control_total_mismatch_blocks_category_total(self):
        source = _source(dict(event_id="bank:1", amount_rub="7", posted_date_msk="2026-04-05"))
        source["control_total_rub"] = "8"
        with self.assertRaisesRegex(ValueError, "independent source control"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={"receipts": source})

    def test_boolean_and_fractional_control_counts_are_rejected(self):
        source = _source()
        for value in (True, 1.5, "0"):
            with self.subTest(value=value):
                bad = dict(source, control_entry_count=value)
                with self.assertRaisesRegex(ValueError, "integer control_entry_count"):
                    calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={"receipts": bad})


if __name__ == "__main__":
    unittest.main()
