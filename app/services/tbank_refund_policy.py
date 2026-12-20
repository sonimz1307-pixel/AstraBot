"""Pure policy helpers for reconciling verified T-Bank refund snapshots.

This module deliberately performs no I/O and never interprets GetState.Amount.
Callers must supply a cumulative refunded amount verified from an authoritative
provider source before asking for a delta.
"""
from __future__ import annotations

from dataclasses import dataclass

STATUS_ACTIONS = {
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


class RefundSnapshotError(ValueError):
    """The provider snapshot is missing, contradictory, or regresses accounting."""


@dataclass(frozen=True)
class RefundDelta:
    original_amount_kopecks: int
    previous_cumulative_kopecks: int
    current_cumulative_kopecks: int
    delta_kopecks: int


def classify_provider_status(status: object) -> str:
    """Map known provider statuses without mutating local financial state."""
    if not isinstance(status, str):
        return "manual_review"
    return STATUS_ACTIONS.get(status, "manual_review")


def calculate_verified_refund_delta(
    *,
    provider_status: str,
    original_amount_kopecks: int,
    previous_cumulative_kopecks: int,
    verified_cumulative_kopecks: int | None,
) -> RefundDelta:
    """Calculate a delta only from an independently verified cumulative refund.

    The verified amount must not be copied from an ambiguous Amount field.
    This helper is intentionally strict and has no provider/API access.
    """
    if not isinstance(provider_status, str) or provider_status not in {"REFUNDED", "PARTIAL_REFUNDED"}:
        raise RefundSnapshotError("provider status is not a settled refund")
    values = (original_amount_kopecks, previous_cumulative_kopecks, verified_cumulative_kopecks)
    if any(type(value) is not int for value in values):
        raise RefundSnapshotError("refund amounts must be verified integer kopecks")
    assert verified_cumulative_kopecks is not None
    if original_amount_kopecks <= 0:
        raise RefundSnapshotError("original amount must be positive")
    if not 0 <= previous_cumulative_kopecks <= original_amount_kopecks:
        raise RefundSnapshotError("previous cumulative refund is outside payment bounds")
    if not 0 <= verified_cumulative_kopecks <= original_amount_kopecks:
        raise RefundSnapshotError("verified cumulative refund is outside payment bounds")
    if verified_cumulative_kopecks < previous_cumulative_kopecks:
        raise RefundSnapshotError("stale refund snapshot would regress cumulative amount")
    if provider_status == "REFUNDED" and verified_cumulative_kopecks != original_amount_kopecks:
        raise RefundSnapshotError("full-refund status conflicts with cumulative amount")
    if provider_status == "PARTIAL_REFUNDED" and not (
        0 < verified_cumulative_kopecks < original_amount_kopecks
    ):
        raise RefundSnapshotError("partial-refund status conflicts with cumulative amount")
    return RefundDelta(
        original_amount_kopecks=original_amount_kopecks,
        previous_cumulative_kopecks=previous_cumulative_kopecks,
        current_cumulative_kopecks=verified_cumulative_kopecks,
        delta_kopecks=verified_cumulative_kopecks - previous_cumulative_kopecks,
    )
