"""Reconcile T-Bank receipts with normalized settlement evidence in RUB."""

from decimal import Decimal

from analytics.tbank_receipts import _canonical_order_id, _read_verified_tbank_orders, _receipt_totals


def reconcile_tbank_cash(connection, *, order_ids, refund_entries=(), fee_entries=(),
                        expected_refund_ids=None, expected_fee_ids=None):
    """Reconcile cash over an explicit selection of original orders.

    Refunds and fees must be finalized operations from independently verified
    evidence. Every entry needs a unique entry_id and source_ref, an order_id,
    a bank_payment_id, currency RUB and an integer amount_kopecks. Source
    references are unique across the selected refund and fee exports, preventing
    the same bank operation from being counted twice or classified twice.
    Expected IDs are caller-supplied selection controls only; they do not prove
    that the selected export is complete. Without a signed, trusted source-scope
    attestation for the refund and fee exports, all cash-outflow totals remain
    diagnostic and net cash is blocked. This is reconciliation by original
    order, not a calendar settlement report.
    """
    orders = _read_verified_tbank_orders(connection, order_ids)
    cash = _receipt_totals(orders)
    seen_source_refs = set()
    refunds, refund_selection_matches = _reconcile_outflows(
        refund_entries, expected_refund_ids, orders, kind="refund",
        seen_source_refs=seen_source_refs,
    )
    fees, fee_selection_matches = _reconcile_outflows(
        fee_entries, expected_fee_ids, orders, kind="fee",
        seen_source_refs=seen_source_refs,
    )
    recorded_refunds = Decimal(sum(refunds.values())).scaleb(-2)
    recorded_fees = Decimal(sum(fees.values())).scaleb(-2)
    # Caller-provided ID lists can confirm a selected subset, but cannot prove
    # that the provider export enumerated every refund/fee for the account-period.
    # Keep raw totals for diagnostics and fail closed for cash reporting.
    return dict(
        **cash,
        recorded_cash_refunds_rub=recorded_refunds,
        recorded_payment_fees_rub=recorded_fees,
        refund_selection_matches=refund_selection_matches,
        fee_selection_matches=fee_selection_matches,
        cash_refunds_rub=None,
        payment_fees_rub=None,
        receipts_after_refunds_rub=None,
        net_after_fees_rub=None,
        cash_scope_authenticated=False,
        release_eligible=False,
        release_block_reason="T-Bank refund and fee exports lack signed authoritative source-scope attestations",
    )


def _reconcile_outflows(entries, expected_ids, orders, *, kind, seen_source_refs):
    if not isinstance(entries, (list, tuple)):
        raise ValueError(f"T-Bank {kind} entries must be a list or tuple")
    if expected_ids is not None:
        if not isinstance(expected_ids, (list, tuple)) or not all(_reference(key) for key in expected_ids):
            raise ValueError(f"Expected T-Bank {kind} IDs must be a list or tuple of nonempty references")
        if len(set(expected_ids)) != len(expected_ids):
            raise ValueError(f"Duplicate expected T-Bank {kind} ID")

    totals = {}
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"Each T-Bank {kind} entry must be a mapping")
        entry_id = entry.get("entry_id")
        source_ref = entry.get("source_ref")
        if not _reference(entry_id) or entry_id in seen:
            raise ValueError(f"T-Bank {kind} requires a unique entry ID")
        if not _reference(source_ref):
            raise ValueError(f"T-Bank {kind} requires a nonempty source reference")
        if source_ref in seen_source_refs:
            raise ValueError("Duplicate T-Bank source_ref across selected settlement entries")
        order_id = _canonical_order_id(entry.get("order_id"))
        order = orders.get(order_id)
        if order is None or entry.get("bank_payment_id") != order["bank_payment_id"]:
            raise ValueError(f"T-Bank {kind} does not match the selected order and bank payment ID")
        amount = entry.get("amount_kopecks")
        if entry.get("currency") != "RUB" or type(amount) is not int or amount < (1 if kind == "refund" else 0):
            raise ValueError(f"T-Bank {kind} requires a valid integer RUB kopeck amount")
        seen.add(entry_id)
        seen_source_refs.add(source_ref)
        totals[order_id] = totals.get(order_id, 0) + amount
        if kind == "refund" and totals[order_id] > order["amount_kopecks"]:
            raise ValueError("T-Bank refunds exceed the original payment amount")

    if expected_ids is not None and set(expected_ids) != seen:
        raise ValueError(f"T-Bank {kind} evidence does not match the independently verified IDs")
    complete = expected_ids is not None and (kind == "refund" or totals.keys() == orders.keys())
    return totals, complete


def _reference(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()
