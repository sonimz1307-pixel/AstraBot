"""Midjourney video debits and refunds through the normal NABEX ledger."""

from uuid import UUID, uuid5

import billing_db


DEBIT_REASON = "midjourney_video"
REFUND_REASON = "midjourney_video_refund"


class InsufficientMidjourneyBalance(RuntimeError):
    pass


def ledger_counts(user_id, intent_id, cost):
    ref_id = str(UUID(intent_id))
    owner_id = billing_db.resolve_billing_user_id(user_id)
    response = (
        billing_db.supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,reason,delta_tokens,ref_id")
        .eq("telegram_user_id", owner_id).eq("ref_id", ref_id)
        .in_("reason", [DEBIT_REASON, REFUND_REASON]).execute()
    )
    rows = response.data or []
    result = {}
    for reason, delta in ((DEBIT_REASON, -cost), (REFUND_REASON, cost)):
        entries = [row for row in rows if row["reason"] == reason]
        if len(entries) > 1 or any(int(row["delta_tokens"]) != delta for row in entries):
            raise RuntimeError("Unexpected Midjourney ledger amount or duplicate")
        result[reason] = len(entries)
    return result


def settle(user_id, intent_id, cost, *, refund=False):
    if cost <= 0:
        raise ValueError("Midjourney charge must be positive")
    ref_id = UUID(intent_id)
    reason = REFUND_REASON if refund else DEBIT_REASON
    counts = ledger_counts(user_id, intent_id, cost)
    if counts[reason]:
        return
    if refund and not counts[DEBIT_REASON]:
        raise RuntimeError("Midjourney refund requires a verified debit")
    if not refund and billing_db.get_balance(user_id) < cost:
        raise InsufficientMidjourneyBalance("Недостаточно тестовых токенов.")
    try:
        billing_db.add_tokens(
            user_id, cost if refund else -cost, reason=reason, ref_id=str(ref_id),
            ledger_id=str(uuid5(ref_id, reason)), meta={"surface": "telegram", "origin": "midjourney_video"},
        )
    except Exception:
        if ledger_counts(user_id, intent_id, cost)[reason] != 1:
            raise
    if ledger_counts(user_id, intent_id, cost)[reason] != 1:
        raise RuntimeError("Midjourney billing operation was not confirmed")
