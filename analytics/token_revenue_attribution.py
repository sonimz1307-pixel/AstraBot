"""Evidence-based attribution of paid token receipts to model usage.

This is a deterministic FIFO allocation helper, not a ledger reader. Callers
must supply complete, authoritative top-ups, verified bonus credits, debits and
token refunds. Bonus lots have no cash value. Cash refunds are handled
separately by the cash statement and are not subtracted here.
"""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from heapq import heappop, heappush
from operator import itemgetter
from zoneinfo import ZoneInfo

_TOP_UP, _DEBIT, _REFUND, _TRANSFER = range(4)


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


def _verified_refunds(token_refunds, debits, transfers):
    debit_times = {(debit["user_id"], debit["at"]) for debit in debits.values()}
    refunds = defaultdict(list)
    seen_ids = set()
    for refund in token_refunds:
        if not isinstance(refund, dict):
            raise ValueError("Each token refund must be a mapping")
        charge_id = refund.get("charge_id")
        if not isinstance(charge_id, str) or charge_id not in debits:
            raise ValueError("Token refund requires a known charge_id")
        debit = debits[charge_id]
        user_id = _positive_int(refund.get("user_id"), "refund user_id")
        tokens = _positive_int(refund.get("tokens"), "refund tokens")
        if tokens > debit["tokens"] or (tokens < debit["tokens"] and user_id == debit["user_id"]):
            raise ValueError("Full token refund must match the debit owner and quantity")
        at = _timestamp(refund.get("refunded_at"), "refunded_at")
        if at <= debit["at"] or (user_id, at) in debit_times:
            raise ValueError("Token refund order is ambiguous or precedes the debit")
        if user_id != debit["user_id"]:
            source = debit["user_id"]
            relevant = [item for moved_at, _, _, item in transfers
                        if debit["at"] < moved_at <= at
                        and {source, user_id} & {item["user_id"], item["target_user_id"]}]
            if (len(relevant) != 1 or relevant[0]["user_id"] != source
                    or relevant[0]["target_user_id"] != user_id):
                raise ValueError("Full token refund must match the debit owner and quantity unless a verified transfer matches")
        refund_id = refund.get("refund_event_id")
        if refund_id is not None:
            if not isinstance(refund_id, str) or not refund_id.strip() or refund_id in seen_ids:
                raise ValueError("Duplicate or invalid refund event ID")
            seen_ids.add(refund_id)
        refunds[charge_id].append((at, user_id, tokens, refund_id))
    for charge_id, entries in refunds.items():
        debit = debits[charge_id]
        if len(entries) > 1 and (any(event_id is None or owner == debit["user_id"] for _, owner, _, event_id in entries)
                                 or len({owner for _, owner, _, _ in entries}) != 1
                                 or len({at for at, _, _, _ in entries}) != len(entries)):
            raise ValueError("Duplicate token refund for charge_id or ambiguous refund evidence")
        if sum(tokens for _, _, tokens, _ in entries) > debit["tokens"]:
            raise ValueError("Total token refunds exceed the original debit")
    return refunds


def attribute_paid_token_revenue(
    *, paid_topups, token_debits, token_refunds=(), bonus_credits=(),
    verified_balance_transfers=(),
):
    """Allocate paid top-up RUB to models as paid tokens are consumed, FIFO.

    Every event requires the canonical positive integer billing user_id.
    Top-ups also require payment_id, tokens, amount_rub and credited_at.
    Debits also require charge_id, tokens, model and charged_at.
    Events are ordered by timestamp; a debit at the exact same instant as a
    top-up is processed after the top-up. Verified bonus credits require
    bonus_id, tokens and credited_at. They enter FIFO with no cash value.
    Debits that exceed known lots are reported as unattributed.

    A full token refund requires charge_id, tokens and refunded_at. Its debit
    holds the original paid lots until the refund time, then restores them in
    their original FIFO order. Only unrefunded debits contribute model revenue.
    The result reflects the end of the supplied history.

    A verified full-balance transfer requires transfer_id, source_user_id,
    target_user_id, tokens and transferred_at. The caller must prove the
    movement and its order from complete ledger history. The live source lots
    move intact, keeping their acquisition times and prices.
    """
    if not all(isinstance(events, (list, tuple))
               for events in (paid_topups, token_debits, token_refunds, bonus_credits,
                              verified_balance_transfers)):
        raise ValueError("Token event sources must be lists or tuples")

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

    # FIFO order must come from source timestamps, never an arbitrary ID sort.
    # Two credits for the same owner at the same instant have no authoritative
    # ordering, so reject them rather than silently choosing a different lot.
    paid_credit_keys = [(lot["user_id"], lot["at"]) for lot in lots]
    if len(paid_credit_keys) != len(set(paid_credit_keys)):
        raise ValueError("Paid credit order is ambiguous")

    bonus_lots = {}
    bonus_credit_keys = set()
    paid_credit_times = set(paid_credit_keys)
    for item in bonus_credits:
        if not isinstance(item, dict):
            raise ValueError("Each bonus credit must be a mapping")
        bonus_id = item.get("bonus_id")
        if not isinstance(bonus_id, str) or not bonus_id.strip() or bonus_id in bonus_lots:
            raise ValueError("Missing or duplicate bonus_id")
        user_id = _positive_int(item.get("user_id"), "bonus user_id")
        at = _timestamp(item.get("credited_at"), "bonus credited_at")
        credit_key = (user_id, at)
        if credit_key in paid_credit_times or credit_key in bonus_credit_keys:
            raise ValueError("Paid and bonus credit order is ambiguous")
        bonus_credit_keys.add(credit_key)
        bonus_lots[bonus_id] = {"at": at, "payment_id": None, "user_id": user_id,
                                "remaining": _positive_int(item.get("tokens"), "bonus tokens")}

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

    events = [(lot["at"], _TOP_UP, lot["payment_id"], lot) for lot in lots]
    events.extend((lot["at"], _TOP_UP, bonus_id, lot) for bonus_id, lot in bonus_lots.items())
    events.extend((debit["at"], _DEBIT, charge_id, debit) for charge_id, debit in debits.items())
    transfers = list(_balance_transfer_events(verified_balance_transfers, events)) if verified_balance_transfers else []
    refunds = _verified_refunds(token_refunds, debits, transfers)
    refund_events = [(at, _REFUND, charge_id, {"user_id": owner, "tokens": tokens})
                     for charge_id, entries in refunds.items() for at, owner, tokens, _ in entries]
    if transfers:
        transfers = list(_balance_transfer_events(verified_balance_transfers, events + refund_events))
    events.extend(refund_events)
    events.extend(transfers)
    events.sort(key=itemgetter(0, 1, 2))
    available_by_user = defaultdict(list)
    incomplete_owners = set()
    pending_refunds = defaultdict(int)
    held_by_charge = {charge_id: [] for charge_id in refunds}
    by_model = {}
    allocations = []
    unattributed_tokens = 0
    bonus_tokens_used = 0

    for at, kind, event_id, item in events:
        user_id = item["user_id"]
        available = available_by_user[user_id]
        if kind == _TOP_UP:
            heappush(available, (at, event_id, item))
            continue
        if kind == _REFUND:
            crosses_balances = user_id != debits[event_id]["user_id"]
            if not crosses_balances:
                pending_refunds[user_id] -= 1
            held = held_by_charge[event_id]
            to_restore = item["tokens"]
            while held and to_restore:
                lot_entry, held_tokens = held.pop()
                tokens = min(to_restore, held_tokens)
                to_restore -= tokens
                if tokens < held_tokens:
                    held.append((lot_entry, held_tokens - tokens))
                lot = lot_entry[2]
                if crosses_balances and any(entry[0] == lot_entry[0] and entry is not lot_entry for entry in available):
                    raise ValueError("FIFO order of restored lots is ambiguous")
                if lot["remaining"] == 0:
                    heappush(available, lot_entry)
                lot["remaining"] += tokens
            continue
        if kind == _TRANSFER:
            target_id = item["target_user_id"]
            if user_id in incomplete_owners or target_id in incomplete_owners:
                raise ValueError("Balance transfer requires complete FIFO history on both balances")
            if pending_refunds[user_id] or pending_refunds[target_id]:
                raise ValueError("Balance transfer order relative to held refund lots is unresolved")
            _move_full_balance(available, available_by_user[target_id], item["tokens"])
            continue

        held = held_by_charge.get(event_id)
        refunded_tokens = sum(entry[2] for entry in refunds.get(event_id, ()))
        remaining = item["tokens"]
        attributed = Decimal("0")
        used_bonus = 0
        while remaining and available:
            lot_entry = available[0]
            lot = lot_entry[2]
            take = min(remaining, lot["remaining"])
            # A partial refund restores the tail of the original FIFO debit.
            retained = min(take, max(0, remaining - refunded_tokens))
            if retained < take:
                held.append((lot_entry, take - retained))
            if lot["payment_id"] is None:
                used_bonus += retained
            elif retained:
                value = lot["unit_price"] * retained
                attributed += value
                allocations.append({
                    "charge_id": event_id, "payment_id": lot["payment_id"],
                    "model": item["model"], "tokens": retained, "attributed_revenue_rub": value,
                })
            lot["remaining"] -= take
            remaining -= take
            if lot["remaining"] == 0:
                heappop(available)
        if remaining:
            incomplete_owners.add(user_id)
        if held is not None:
            if refunds[event_id][0][1] == user_id:
                pending_refunds[user_id] += 1
            if refunded_tokens == item["tokens"]:
                continue
            if remaining:
                raise ValueError("Partial token refund requires a fully classified original debit")
        model = by_model.setdefault(item["model"], {
            "model": item["model"], "attributed_revenue_rub": Decimal("0"),
            "attributed_tokens": 0, "unattributed_tokens": 0,
        })
        model["attributed_revenue_rub"] += attributed
        model["attributed_tokens"] += item["tokens"] - refunded_tokens - remaining - used_bonus
        model["unattributed_tokens"] += remaining
        if bonus_lots:
            model["bonus_tokens"] = model.get("bonus_tokens", 0) + used_bonus
        bonus_tokens_used += used_bonus
        unattributed_tokens += remaining

    result = {
        "models": sorted(by_model.values(), key=lambda row: row["model"].casefold()),
        "allocations": allocations,
        "unattributed_tokens": unattributed_tokens,
        "unconsumed_paid_tokens": sum(lot["remaining"] for lot in lots),
        "policy": "fifo_paid_token_consumption",
        "cash_refunds_included": False,
    }
    if bonus_lots:
        result["bonus_tokens_used"] = bonus_tokens_used
        result["unconsumed_bonus_tokens"] = sum(lot["remaining"] for lot in bonus_lots.values())
    return result


def _balance_transfer_events(transfers, existing_events):
    occupied_times = {(item["user_id"], at) for at, _, _, item in existing_events}
    seen_ids = set()
    for transfer in transfers:
        if not isinstance(transfer, dict):
            raise ValueError("Each balance transfer must be a mapping")
        transfer_id = transfer.get("transfer_id")
        if not isinstance(transfer_id, str) or not transfer_id.strip() or transfer_id in seen_ids:
            raise ValueError("Missing or duplicate transfer_id")
        seen_ids.add(transfer_id)
        source = _positive_int(transfer.get("source_user_id"), "transfer source_user_id")
        target = _positive_int(transfer.get("target_user_id"), "transfer target_user_id")
        if source == target:
            raise ValueError("Balance transfer requires distinct owners")
        at = _timestamp(transfer.get("transferred_at"), "transferred_at")
        movement_times = {(source, at), (target, at)}
        if occupied_times & movement_times:
            raise ValueError("Balance transfer order is ambiguous")
        occupied_times.update(movement_times)
        tokens = _positive_int(transfer.get("tokens"), "transfer tokens")
        yield at, _TRANSFER, transfer_id, {"user_id": source, "target_user_id": target, "tokens": tokens}


def _move_full_balance(source, target, tokens):
    if sum(lot["remaining"] for _, _, lot in source) != tokens:
        raise ValueError("Balance transfer does not match the full remaining source balance")
    if {at for at, _, _ in source} & {at for at, _, _ in target}:
        raise ValueError("FIFO order of merged lots is ambiguous")
    for entry in source:
        heappush(target, entry)
    source.clear()


def attribute_paid_token_revenue_for_period(
    *, paid_topups, token_debits, start_at, end_at,
    token_refunds=(), bonus_credits=(), timezone_name="Europe/Moscow",
    full_history_verified=False, verified_balance_transfers=(),
):
    """Attribute token consumption in a half-open local reporting window.

    All top-ups, debits and refunds before the period end are replayed so
    opening paid-token lots retain their FIFO value. Only debits in
    [start_at, end_at) contribute to this period. Refunds after end_at cannot
    rewrite a closed period. Cash refunds remain outside this token ledger.

    The caller must independently verify that the supplied source history is
    complete; this helper never infers completeness from a zero remainder.
    """
    if type(full_history_verified) is not bool:
        raise ValueError("Full-history verification must be explicit")
    if not isinstance(timezone_name, str) or not timezone_name.strip():
        raise ValueError("Reporting timezone is required")
    try:
        reporting_zone = ZoneInfo(timezone_name)
    except Exception:
        raise ValueError("Unknown reporting timezone") from None
    start = _timestamp(start_at, "period start")
    end = _timestamp(end_at, "period end")
    if start >= end:
        raise ValueError("Reporting period start must precede end")

    def before_end(event, field):
        return _timestamp(event.get(field), field) < end

    # Keep opening lots and all intervening movements needed to reproduce
    # the token balance at the end of the selected period.
    period_topups = [item for item in paid_topups if before_end(item, "credited_at")]
    period_debits = [item for item in token_debits if before_end(item, "charged_at")]
    period_refunds = [item for item in token_refunds if before_end(item, "refunded_at")]
    period_bonuses = [item for item in bonus_credits if before_end(item, "credited_at")]
    period_transfers = [item for item in verified_balance_transfers if before_end(item, "transferred_at")]

    replay = attribute_paid_token_revenue(
        paid_topups=period_topups, token_debits=period_debits,
        token_refunds=period_refunds, bonus_credits=period_bonuses,
        verified_balance_transfers=period_transfers,
    )
    selected_debits = {
        item["charge_id"]: item for item in period_debits
        if start <= _timestamp(item["charged_at"], "charged_at") < end
    }
    selected_allocations = [
        item for item in replay["allocations"]
        if item["charge_id"] in selected_debits
    ]
    by_model = {}
    for debit in selected_debits.values():
        model = debit["model"].strip()
        by_model.setdefault(model, {
            "model": model,
            "attributed_revenue_rub": Decimal("0"),
            "attributed_tokens": 0,
            "unattributed_tokens": None if replay["unattributed_tokens"] else 0,
            "is_complete": bool(full_history_verified and replay["unattributed_tokens"] == 0),
        })
    for allocation in selected_allocations:
        row = by_model[allocation["model"]]
        row["attributed_revenue_rub"] += allocation["attributed_revenue_rub"]
        row["attributed_tokens"] += allocation["tokens"]

    complete = bool(full_history_verified and replay["unattributed_tokens"] == 0)
    if not complete:
        for row in by_model.values():
            row["attributed_revenue_rub"] = None
            row["is_complete"] = False

    return {
        "models": sorted(by_model.values(), key=lambda row: row["model"].casefold()),
        "allocations": selected_allocations if complete else [],
        "period_revenue_rub": (
            sum((row["attributed_revenue_rub"] for row in by_model.values()), Decimal("0"))
            if complete else None
        ),
        "period_start": start.astimezone(reporting_zone).isoformat(),
        "period_end_exclusive": end.astimezone(reporting_zone).isoformat(),
        "reporting_timezone": timezone_name,
        "period_complete": complete,
        "full_history_verified": full_history_verified,
        "unattributed_tokens_before_period_end": replay["unattributed_tokens"],
        "cash_refunds_included": False,
        "policy": "fifo_paid_token_consumption",
    }
