"""Evidence-based attribution of paid token receipts to model usage.

This is a deterministic FIFO allocation helper, not a ledger reader. Callers
must supply complete, authoritative top-ups, debits and token refunds. Free,
promotional, opening-balance and unknown token lots are deliberately excluded
from attributed cash revenue. Cash refunds are handled separately by the cash
statement and are not subtracted here.
"""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from heapq import heappop, heappush
from operator import itemgetter

_TOP_UP, _DEBIT, _REFUND = range(3)


def _positive_money(value, field):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Invalid {field}") from None
    if not result.is_finite() or result <= 0:
        raise ValueError(f"Invalid {field}")
    return result


def _positive_int(value, field):
    if type(value) is not int or value <= 0:
        raise ValueError(f"Invalid {field}")
    return value


def _timestamp(value, field):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _full_refund_times(token_refunds, debits):
    debit_times = {(debit["user_id"], debit["at"]) for debit in debits.values()}
    refunds = {}
    for refund in token_refunds:
        if not isinstance(refund, dict):
            raise ValueError("Each token refund must be a mapping")
        charge_id = refund.get("charge_id")
        if not isinstance(charge_id, str) or charge_id not in debits:
            raise ValueError("Token refund requires a known charge_id")
        if charge_id in refunds:
            raise ValueError("Duplicate token refund for charge_id")
        debit = debits[charge_id]
        user_id = _positive_int(refund.get("user_id"), "refund user_id")
        tokens = _positive_int(refund.get("tokens"), "refund tokens")
        if user_id != debit["user_id"] or tokens != debit["tokens"]:
            raise ValueError("Full token refund must match the debit owner and quantity")
        at = _timestamp(refund.get("refunded_at"), "refunded_at")
        if at <= debit["at"] or (user_id, at) in debit_times:
            raise ValueError("Token refund order is ambiguous or precedes the debit")
        refunds[charge_id] = at
    return refunds


def attribute_paid_token_revenue(*, paid_topups, token_debits, token_refunds=()):
    """Allocate paid top-up RUB to models as paid tokens are consumed, FIFO.

    Every event requires the canonical positive integer billing user_id.
    Top-ups also require payment_id, tokens, amount_rub and credited_at.
    Debits also require charge_id, tokens, model and charged_at.
    Events are ordered by timestamp; a debit at the exact same instant as a
    top-up is processed after the top-up. Debits that exceed known paid lots
    are reported as unattributed (e.g. free/promotional/opening balance).

    A full token refund requires charge_id, tokens and refunded_at. Its debit
    holds the original paid lots until the refund time, then restores them in
    their original FIFO order. Only unrefunded debits contribute model revenue.
    The result reflects the end of the supplied history.
    """
    if not all(isinstance(events, (list, tuple)) for events in (paid_topups, token_debits, token_refunds)):
        raise ValueError("Top-ups, token debits and token refunds must be lists or tuples")

    lots = []
    seen_payments = set()
    for item in paid_topups:
        if not isinstance(item, dict):
            raise ValueError("Each paid top-up must be a mapping")
        payment_id = item.get("payment_id")
        if not isinstance(payment_id, str) or not payment_id.strip() or payment_id in seen_payments:
            raise ValueError("Missing or duplicate payment_id")
        seen_payments.add(payment_id)
        tokens = _positive_int(item.get("tokens"), "top-up tokens")
        amount = _positive_money(item.get("amount_rub"), "top-up amount_rub")
        at = _timestamp(item.get("credited_at"), "credited_at")
        lots.append({"at": at, "payment_id": payment_id,
                     "user_id": _positive_int(item.get("user_id"), "top-up user_id"),
                     "remaining": tokens, "unit_price": amount / Decimal(tokens)})

    debits = {}
    for item in token_debits:
        if not isinstance(item, dict):
            raise ValueError("Each token debit must be a mapping")
        charge_id, model = item.get("charge_id"), item.get("model")
        if not isinstance(charge_id, str) or not charge_id.strip() or charge_id in debits:
            raise ValueError("Missing or duplicate charge_id")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Each token debit requires a model")
        debits[charge_id] = {"at": _timestamp(item.get("charged_at"), "charged_at"),
                             "model": model.strip(),
                             "user_id": _positive_int(item.get("user_id"), "debit user_id"),
                             "tokens": _positive_int(item.get("tokens"), "debit tokens")}

    refunds = _full_refund_times(token_refunds, debits) if token_refunds else {}
    events = [(lot["at"], _TOP_UP, lot["payment_id"], lot) for lot in lots]
    events.extend((debit["at"], _DEBIT, charge_id, debit) for charge_id, debit in debits.items())
    events.extend((at, _REFUND, charge_id, debits[charge_id]) for charge_id, at in refunds.items())
    events.sort(key=itemgetter(0, 1, 2))
    available_by_user = defaultdict(list)
    held_by_charge = {charge_id: [] for charge_id in refunds}
    by_model = {}
    allocations = []
    unattributed_tokens = 0

    for at, kind, event_id, item in events:
        available = available_by_user[item["user_id"]]
        if kind == _TOP_UP:
            heappush(available, (at, event_id, item))
            continue
        if kind == _REFUND:
            for lot_entry, tokens in held_by_charge.pop(event_id):
                lot = lot_entry[2]
                if lot["remaining"] == 0:
                    heappush(available, lot_entry)
                lot["remaining"] += tokens
            continue

        held = held_by_charge.get(event_id)
        remaining = item["tokens"]
        attributed = Decimal("0")
        while remaining and available:
            lot_entry = available[0]
            lot = lot_entry[2]
            take = min(remaining, lot["remaining"])
            if held is None:
                value = lot["unit_price"] * take
                attributed += value
                allocations.append({
                    "charge_id": event_id, "payment_id": lot["payment_id"],
                    "model": item["model"], "tokens": take, "attributed_revenue_rub": value,
                })
            else:
                held.append((lot_entry, take))
            lot["remaining"] -= take
            remaining -= take
            if lot["remaining"] == 0:
                heappop(available)
        if held is not None:
            continue
        model = by_model.setdefault(item["model"], {
            "model": item["model"], "attributed_revenue_rub": Decimal("0"),
            "attributed_tokens": 0, "unattributed_tokens": 0,
        })
        model["attributed_revenue_rub"] += attributed
        model["attributed_tokens"] += item["tokens"] - remaining
        model["unattributed_tokens"] += remaining
        unattributed_tokens += remaining

    return {
        "models": sorted(by_model.values(), key=lambda row: row["model"].casefold()),
        "allocations": allocations,
        "unattributed_tokens": unattributed_tokens,
        "unconsumed_paid_tokens": sum(lot["remaining"] for lot in lots),
        "policy": "fifo_paid_token_consumption",
        "cash_refunds_included": False,
    }
