"""Unit tests for pure T-Bank refund policy helpers; no DB or network access."""
import unittest

from app.services.tbank_refund_policy import (
    RefundSnapshotError,
    calculate_verified_refund_delta,
    classify_provider_status,
)


class RefundPolicyTests(unittest.TestCase):
    def test_provider_statuses_keep_authorization_and_settled_refunds_separate(self):
        expected = {
            "CANCELED": "payment_not_settled",
            "REJECTED": "payment_not_settled",
            "DEADLINE_EXPIRED": "payment_not_settled",
            "CONFIRMED": "settled_payment",
            "REFUNDING": "refund_in_progress",
            "REVERSING": "reversal_in_progress",
            "REVERSED": "authorization_released",
            "PARTIAL_REVERSED": "authorization_partially_released",
            "REFUNDED": "refund_reconciliation",
            "PARTIAL_REFUNDED": "refund_reconciliation",
        }
        for status, action in expected.items():
            with self.subTest(status=status):
                self.assertEqual(classify_provider_status(status), action)

    def test_unknown_or_malformed_status_requires_manual_review(self):
        for status in ("AUTHORIZED", "", None, 123):
            with self.subTest(status=status):
                self.assertEqual(classify_provider_status(status), "manual_review")

    def test_first_partial_refund_delta_uses_verified_cumulative_amount(self):
        result = calculate_verified_refund_delta(
            provider_status="PARTIAL_REFUNDED",
            original_amount_kopecks=10_000,
            previous_cumulative_kopecks=0,
            verified_cumulative_kopecks=2_500,
        )
        self.assertEqual(result.delta_kopecks, 2_500)

    def test_multiple_partial_refunds_calculate_only_new_delta(self):
        result = calculate_verified_refund_delta(
            provider_status="PARTIAL_REFUNDED",
            original_amount_kopecks=10_000,
            previous_cumulative_kopecks=2_500,
            verified_cumulative_kopecks=6_000,
        )
        self.assertEqual(result.delta_kopecks, 3_500)

    def test_duplicate_snapshot_is_zero_delta(self):
        result = calculate_verified_refund_delta(
            provider_status="PARTIAL_REFUNDED",
            original_amount_kopecks=10_000,
            previous_cumulative_kopecks=6_000,
            verified_cumulative_kopecks=6_000,
        )
        self.assertEqual(result.delta_kopecks, 0)

    def test_full_refund_requires_full_cumulative_amount(self):
        result = calculate_verified_refund_delta(
            provider_status="REFUNDED",
            original_amount_kopecks=10_000,
            previous_cumulative_kopecks=6_000,
            verified_cumulative_kopecks=10_000,
        )
        self.assertEqual(result.delta_kopecks, 4_000)
        with self.assertRaises(RefundSnapshotError):
            calculate_verified_refund_delta(
                provider_status="REFUNDED",
                original_amount_kopecks=10_000,
                previous_cumulative_kopecks=0,
                verified_cumulative_kopecks=9_999,
            )

    def test_stale_snapshot_cannot_reduce_cumulative_refund(self):
        with self.assertRaisesRegex(RefundSnapshotError, "stale"):
            calculate_verified_refund_delta(
                provider_status="PARTIAL_REFUNDED",
                original_amount_kopecks=10_000,
                previous_cumulative_kopecks=6_000,
                verified_cumulative_kopecks=2_500,
            )

    def test_amount_over_original_payment_is_rejected(self):
        with self.assertRaises(RefundSnapshotError):
            calculate_verified_refund_delta(
                provider_status="REFUNDED",
                original_amount_kopecks=10_000,
                previous_cumulative_kopecks=0,
                verified_cumulative_kopecks=10_001,
            )

    def test_authorization_reversal_never_creates_refund_delta(self):
        for status in ("REVERSED", "PARTIAL_REVERSED", "CONFIRMED"):
            with self.subTest(status=status), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status=status,
                    original_amount_kopecks=10_000,
                    previous_cumulative_kopecks=0,
                    verified_cumulative_kopecks=10_000,
                )

    def test_ambiguous_or_non_integer_amount_is_rejected(self):
        for value in (None, "2500", 2_500.0, True):
            with self.subTest(value=value), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status="PARTIAL_REFUNDED",
                    original_amount_kopecks=10_000,
                    previous_cumulative_kopecks=0,
                    verified_cumulative_kopecks=value,
                )



    def test_malformed_provider_status_is_rejected_without_type_error(self):
        for status in (None, 123, [], {}, True):
            with self.subTest(status=status), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status=status,
                    original_amount_kopecks=10_000,
                    previous_cumulative_kopecks=0,
                    verified_cumulative_kopecks=2_500,
                )

    def test_unknown_provider_status_is_rejected(self):
        for status in ("AUTHORIZED", "CANCELED", "REVERSED", "PARTIAL_REVERSED", ""):
            with self.subTest(status=status), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status=status,
                    original_amount_kopecks=10_000,
                    previous_cumulative_kopecks=0,
                    verified_cumulative_kopecks=2_500,
                )

    def test_non_positive_original_amount_is_rejected(self):
        for original in (0, -1):
            with self.subTest(original=original), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status="PARTIAL_REFUNDED",
                    original_amount_kopecks=original,
                    previous_cumulative_kopecks=0,
                    verified_cumulative_kopecks=1,
                )

    def test_previous_cumulative_outside_payment_bounds_is_rejected(self):
        for previous in (-1, 10_001):
            with self.subTest(previous=previous), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status="PARTIAL_REFUNDED",
                    original_amount_kopecks=10_000,
                    previous_cumulative_kopecks=previous,
                    verified_cumulative_kopecks=5_000,
                )

    def test_boolean_and_float_original_or_previous_amounts_are_rejected(self):
        invalid_pairs = ((True, 0), (10_000, False), (10_000.0, 0), (10_000, 0.0))
        for original, previous in invalid_pairs:
            with self.subTest(original=original, previous=previous), self.assertRaises(RefundSnapshotError):
                calculate_verified_refund_delta(
                    provider_status="PARTIAL_REFUNDED",
                    original_amount_kopecks=original,
                    previous_cumulative_kopecks=previous,
                    verified_cumulative_kopecks=2_500,
                )

    def test_zero_cumulative_amount_conflicts_with_partial_refund_status(self):
        with self.assertRaises(RefundSnapshotError):
            calculate_verified_refund_delta(
                provider_status="PARTIAL_REFUNDED",
                original_amount_kopecks=10_000,
                previous_cumulative_kopecks=0,
                verified_cumulative_kopecks=0,
            )


if __name__ == "__main__":
    unittest.main()
