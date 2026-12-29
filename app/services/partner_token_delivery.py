"""Opt-in token reward bridge; not wired to live payment handlers."""
import asyncio
import os
from uuid import UUID

from billing_db import supabase
from app.services.partner_refund_evidence import (
    refresh_tbank_evidence, refresh_yookassa_evidence,
)


async def deliver_token_reward(provider: str, payment_id: str, *, order_id: str = "") -> dict:
    if (os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower() != "tokens"
            or os.getenv("PARTNER_TOKEN_DELIVERY_ENABLED", "") != "1"):
        return {"ok": False, "status": "disabled"}
    if provider not in {"tbank", "yookassa"} or not payment_id or payment_id != payment_id.strip():
        raise ValueError("Invalid payment identity")
    if supabase is None:
        raise RuntimeError("Partner reward store unavailable")
    if provider == "tbank":
        if not order_id:
            response = await asyncio.to_thread(
                lambda: supabase.table("nabex_tbank_orders").select("id")
                .eq("bank_payment_id", payment_id).limit(2).execute()
            )
            rows = response.data or []
            if len(rows) != 1:
                raise RuntimeError("T-Bank payment order not unique")
            order_id = str(rows[0]["id"])
        order_id = str(UUID(order_id))

    async def refresh():
        evidence = await (refresh_tbank_evidence(order_id) if provider == "tbank"
                          else refresh_yookassa_evidence(payment_id))
        expected = "CONFIRMED" if provider == "tbank" else "succeeded"
        if (evidence.get("ok") is not True or evidence.get("provider") != provider
                or evidence.get("payment_id") != payment_id
                or evidence.get("provider_status") != expected
                or evidence.get("refund_detected") is not False
                or evidence.get("refunded_amount_kop") != 0):
            raise RuntimeError("Payment evidence not eligible")

    async def rpc(name):
        response = await asyncio.to_thread(
            lambda: supabase.rpc(name, {"p_provider": provider, "p_payment_id": payment_id}).execute()
        )
        result = response.data
        if not isinstance(result, dict):
            raise RuntimeError("Unexpected partner reward response")
        return result

    await refresh()
    prepared = await rpc("nabex_prepare_partner_token_purchase")
    if provider == "tbank" and prepared.get("status") == "skipped" and prepared.get("reason") == "no_referral":
        return {"ok": True, "status": "skipped", "reason": "no_referral"}
    if prepared.get("status") not in {"prepared", "already_prepared"}:
        return {"ok": False, "status": "review_required"}
    event_id = str(UUID(str(prepared.get("event_id"))))
    await refresh()
    credited = await rpc("nabex_credit_verified_partner_purchase")
    if credited.get("ok") is not True or credited.get("event_id") != event_id:
        raise RuntimeError("Partner reward receipt not confirmed")
    return credited
