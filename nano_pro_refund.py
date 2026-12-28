from uuid import UUID, NAMESPACE_URL, uuid5

from billing_db import add_tokens, resolve_billing_user_id, supabase


def refund(uid, cost, ref, reason):
    reference = str(UUID(str(ref)))
    user = resolve_billing_user_id(uid)
    ledger = supabase.table("bot_balance_ledger")
    matches = ledger.select("id").eq("telegram_user_id", user).eq("ref_id", reference).eq(
        "reason", "nano_banana_pro_new").eq("delta_tokens", -cost).limit(1).execute().data
    if not matches or reason != "nano_banana_pro_new_refund":
        raise ValueError("No matching Nano Banana Pro charge")
    refund_id = str(uuid5(NAMESPACE_URL, f"nabex:nano-banana-pro:refund:{reference}"))
    try:
        add_tokens(uid, cost, reason=reason, ref_id=reference, ledger_id=refund_id)
    except Exception:
        if not ledger.select("id").eq("id", refund_id).eq("telegram_user_id", user).eq(
                "ref_id", reference).eq("delta_tokens", cost).eq("reason", reason).limit(1).execute().data:
            raise
