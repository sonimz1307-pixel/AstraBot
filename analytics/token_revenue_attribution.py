"""Evidence-based attribution of paid token receipts to model usage.

This is a deterministic FIFO allocation helper, not a ledger reader. Callers
must supply complete, authoritative paid top-up lots and debit events. Free,
promotional, opening-balance and unknown token lots are deliberately excluded
from attributed cash revenue. Cash refunds are handled separately by the cash
statement and are not subtracted here.
"""
from collections import defaultdict, deque
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from operator import itemgetter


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


def attribute_paid_token_revenue(*, paid_topups, token_debits):
    """Allocate paid top-up RUB to models as paid tokens are consumed, FIFO.

    Both event types require the canonical positive integer billing user_id.
    Top-ups also require payment_id, tokens, amount_rub and credited_at.
    Debits also require charge_id, tokens, model and charged_at.
    Events are ordered by timestamp; a debit at the exact same instant as a
    top-up is processed after the top-up. Debits that exceed known paid lots
    are reported as unattributed (e.g. free/promotional/opening balance).

    The function refuses ambiguous IDs and does not invent a payment/model link.
    """
    if not isinstance(paid_topups, (list, tuple)) or not isinstance(token_debits, (list, tuple)):
        raise ValueError("Top-ups and token debits must be lists or tuples")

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

    debits = []
    seen_charges = set()
    for item in token_debits:
        if not isinstance(item, dict):
            raise ValueError("Each token debit must be a mapping")
        charge_id, model = item.get("charge_id"), item.get("model")
        if not isinstance(charge_id, str) or not charge_id.strip() or charge_id in seen_charges:
            raise ValueError("Missing or duplicate charge_id")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Each token debit requires a model")
        seen_charges.add(charge_id)
        debits.append({"at": _timestamp(item.get("charged_at"), "charged_at"),
                       "charge_id": charge_id, "model": model.strip(),
                       "user_id": _positive_int(item.get("user_id"), "debit user_id"),
                       "tokens": _positive_int(item.get("tokens"), "debit tokens")})

    events = [(lot["at"], 0, lot["payment_id"], lot) for lot in lots]
    events.extend((debit["at"], 1, debit["charge_id"], debit) for debit in debits)
    events.sort(key=itemgetter(0, 1, 2))
    available_by_user = defaultdict(deque)
    by_model = {}
    allocations = []
    unattributed_tokens = 0

    for _, kind, _, item in events:
        available = available_by_user[item["user_id"]]
        if kind == 0:
            available.append(item)
            continue
        remaining = item["tokens"]
        attributed = Decimal("0")
        while remaining and available:
            lot = available[0]
            take = min(remaining, lot["remaining"])
            value = lot["unit_price"] * take
            attributed += value
            allocations.append({
                "charge_id": item["charge_id"], "payment_id": lot["payment_id"],
                "model": item["model"], "tokens": take, "attributed_revenue_rub": value,
            })
            lot["remaining"] -= take
            remaining -= take
            if lot["remaining"] == 0:
                available.popleft()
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
        "unconsumed_paid_tokens": sum(
            lot["remaining"] for lots in available_by_user.values() for lot in lots
        ),
        "policy": "fifo_paid_token_consumption",
        "cash_refunds_included": False,
    }
