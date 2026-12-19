import unittest
from datetime import date
from decimal import Decimal

from analytics.financial_source_coverage import verify_financial_source_coverage


class FinancialSourceCoverageTests(unittest.TestCase):
    def manifest(self, **changes):
        item = {
            "source_document": "provider-dec.csv",
            "control_entry_count": 2,
            "control_totals_by_currency": {"USD": "3.00"},
            "manifest_source": "provider monthly export index",
            "manifest_reference": "export-2026-12",
        }
        item.update(changes)
        return [item]

    def rows(self):
        return [
            {"entry_id": "cost-1", "source_document": "provider-dec.csv",
             "incurred_at": date(2026, 12, 1), "currency": "USD", "amount": "1.25"},
            {"entry_id": "cost-2", "source_document": "provider-dec.csv",
             "incurred_at": date(2026, 12, 31), "currency": "USD", "amount": "1.75"},
        ]

    def test_complete_provider_document_matches_independent_count_and_currency_total(self):
        result = verify_financial_source_coverage(
            self.rows(), source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertTrue(result["is_complete"])
        self.assertEqual(result["entry_count"], 2)
        self.assertEqual(result["totals_by_currency"]["USD"], Decimal("3.00"))

    def test_count_mismatch_blocks_completeness(self):
        result = verify_financial_source_coverage(
            self.rows()[:1], source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertFalse(result["is_complete"])
        self.assertIn("entry_count_mismatch", result["documents"][0]["issues"])

    def test_amount_mismatch_blocks_completeness_even_when_count_matches(self):
        rows = self.rows()
        rows[1] = {**rows[1], "amount": "1.74"}
        result = verify_financial_source_coverage(
            rows, source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertFalse(result["is_complete"])
        self.assertIn("amount_mismatch:USD", result["documents"][0]["issues"])

    def test_missing_manifest_provenance_is_rejected(self):
        manifest = self.manifest()
        manifest[0]["manifest_reference"] = ""
        with self.assertRaisesRegex(ValueError, "provenance"):
            verify_financial_source_coverage(
                self.rows(), source_kind="provider_cost",
                period_start="2026-12-01", period_end="2027-01-01",
                documents=manifest,
            )

    def test_unlisted_document_blocks_completeness(self):
        rows = self.rows() + [{
            "entry_id": "cost-3", "source_document": "late-invoice.csv",
            "incurred_at": date(2026, 12, 20), "currency": "USD", "amount": "1",
        }]
        result = verify_financial_source_coverage(
            rows, source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["issues"][0]["reason"], "document_not_in_manifest")

    def test_out_of_period_rows_block_completeness(self):
        rows = self.rows()
        rows[1] = {**rows[1], "incurred_at": date(2027, 1, 1)}
        result = verify_financial_source_coverage(
            rows, source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertFalse(result["is_complete"])
        self.assertEqual(result["issues"][0]["reason"], "outside_reporting_period")

    def test_payment_fee_rows_use_payment_fee_identity_and_timestamp(self):
        rows = [{
            "fee_id": "fee-1", "source_document": "processor.csv",
            "charged_at": "2026-12-10T12:00:00Z", "currency": "RUB", "amount": "12.50",
        }]
        result = verify_financial_source_coverage(
            rows, source_kind="payment_fee",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=[{
                "source_document": "processor.csv", "control_entry_count": 1,
                "control_totals_by_currency": {"RUB": "12.50"},
                "manifest_source": "processor settlement summary",
                "manifest_reference": "settlement-2026-12",
            }],
        )
        self.assertTrue(result["is_complete"])
        self.assertEqual(result["totals_by_currency"]["RUB"], Decimal("12.50"))

    def test_source_rows_accept_strict_iso_timestamps_but_reject_garbage(self):
        rows = [{
            "fee_id": "fee-1", "source_document": "processor.csv",
            "charged_at": "2026-12-10T12:00:00Z",
            "currency": "RUB", "amount": "12.50",
        }]
        manifest = [{
            "source_document": "processor.csv", "control_entry_count": 1,
            "control_totals_by_currency": {"RUB": "12.50"},
            "manifest_source": "processor settlement summary",
            "manifest_reference": "settlement-2026-12",
        }]
        result = verify_financial_source_coverage(
            rows, source_kind="payment_fee",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=manifest,
        )
        self.assertTrue(result["is_complete"])
        for invalid in ("2026-12-10T12:00:00Zgarbage", "2026-12-10garbage"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                ValueError, "valid ISO date or timestamp"
            ):
                verify_financial_source_coverage(
                    [{**rows[0], "charged_at": invalid}],
                    source_kind="payment_fee",
                    period_start="2026-12-01", period_end="2027-01-01",
                    documents=manifest,
                )

    def test_period_boundaries_reject_datetime_objects(self):
        from datetime import datetime, timezone
        for invalid in (
            datetime(2026, 12, 1),
            datetime(2026, 12, 1, tzinfo=timezone.utc),
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "valid ISO calendar date"):
                    verify_financial_source_coverage(
                        self.rows(), source_kind="provider_cost",
                        period_start=invalid, period_end=date(2027, 1, 1),
                        documents=self.manifest(),
                    )

    def test_period_dates_reject_timestamp_and_trailing_text_suffixes(self):
        for invalid in ("2026-12-01T00:00:00Z", "2026-12-01garbage", "2026-12-01 "):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "valid ISO calendar date"):
                    verify_financial_source_coverage(
                        self.rows(), source_kind="provider_cost",
                        period_start=invalid, period_end="2027-01-01",
                        documents=self.manifest(),
                    )

    def test_naive_source_timestamps_are_rejected(self):
        manifest = self.manifest()
        for invalid in (
            "2026-12-10T12:00:00",
            "2026-12-10T12:00:00garbage",
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                ValueError, "valid ISO date or timestamp"
            ):
                verify_financial_source_coverage(
                    [{**self.rows()[0], "incurred_at": invalid}],
                    source_kind="provider_cost",
                    period_start="2026-12-01", period_end="2027-01-01",
                    documents=manifest,
                )

        from datetime import datetime
        with self.assertRaisesRegex(ValueError, "timezone"):
            verify_financial_source_coverage(
                [{**self.rows()[0], "incurred_at": datetime(2026, 12, 10, 12, 0)}],
                source_kind="provider_cost",
                period_start="2026-12-01", period_end="2027-01-01",
                documents=manifest,
            )

    def test_timezone_aware_source_timestamps_remain_supported(self):
        from datetime import datetime, timezone
        rows = self.rows()
        rows[0] = {**rows[0], "incurred_at": datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)}
        result = verify_financial_source_coverage(
            rows, source_kind="provider_cost",
            period_start="2026-12-01", period_end="2027-01-01",
            documents=self.manifest(),
        )
        self.assertTrue(result["is_complete"])

    def test_financial_source_identity_rejects_surrounding_whitespace(self):
        rows = self.rows()
        rows[0] = {**rows[0], "entry_id": " cost-1 "}
        with self.assertRaisesRegex(ValueError, "canonical entry_id"):
            verify_financial_source_coverage(
                rows, source_kind="provider_cost",
                period_start="2026-12-01", period_end="2027-01-01",
                documents=self.manifest(),
            )

    def test_duplicate_rows_and_invalid_periods_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            verify_financial_source_coverage(
                self.rows() + [self.rows()[0]], source_kind="provider_cost",
                period_start="2026-12-01", period_end="2027-01-01",
                documents=self.manifest(),
            )
        with self.assertRaisesRegex(ValueError, "precede"):
            verify_financial_source_coverage(
                self.rows(), source_kind="provider_cost",
                period_start="2027-01-01", period_end="2026-12-01",
                documents=self.manifest(),
            )


if __name__ == "__main__":
    unittest.main()
