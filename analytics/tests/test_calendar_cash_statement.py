import unittest
from decimal import Decimal

from analytics.calendar_cash_statement import calendar_cash_statement


def _source(*entries, start="2026-03-01", end="2026-05-02"):
    return dict(coverage_start=start, coverage_end=end, source_ref="verified-settlement-export", entries=entries)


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
            "operating_expenses": _source(),
            "taxes": _source(),
        }
        march = calendar_cash_statement(start="2026-03-01", end="2026-04-01", sources=sources)
        self.assertEqual(march["receipts"], Decimal("100.00"))
        self.assertEqual(march["cash_refunds"], Decimal("0.00"))
        self.assertEqual(march["cash_surplus_after_tax"], Decimal("100.00"))

        april = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources=sources)
        self.assertEqual(april["timezone"], "Europe/Moscow")
        self.assertEqual(april["receipts"], Decimal("0.00"))
        self.assertEqual(april["cash_refunds"], Decimal("25.00"))
        self.assertEqual(april["net_receipts"], Decimal("-25.00"))
        self.assertEqual(april["provider_costs"], Decimal("20.00"))
        self.assertEqual(april["cash_surplus_after_tax"], Decimal("-50.00"))
        self.assertIsNone(april["cash_margin_pct"])

    def test_partial_or_missing_coverage_cannot_be_used_as_zero(self):
        result = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
            "receipts": _source(),
            "cash_refunds": _source(end="2026-04-30"),
        })
        self.assertEqual(result["receipts"], Decimal("0.00"))
        self.assertIsNone(result["cash_refunds"])
        self.assertIsNone(result["payment_fees"])
        self.assertFalse(result["coverage"]["cash_refunds"]["complete"])
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_duplicate_settlement_event_across_categories_is_rejected(self):
        entry = dict(event_id="bank:settlement:1", amount_rub="7", posted_date_msk="2026-04-05")
        with self.assertRaisesRegex(ValueError, "Duplicate settlement event"):
            calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources={
                "operating_expenses": _source(entry), "taxes": _source(entry),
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
