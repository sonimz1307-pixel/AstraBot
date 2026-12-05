"""Read-only workspace view of a YooKassa payment.

This module deliberately does not reconcile payments, update intents, credit tokens,
or apply partner commissions. Those actions belong to the explicit POST workflow.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from billing_db import resolve_billing_user_id
from yookassa_accounts import intent_account
from yookassa_flow import fetch_yookassa_payment
from yookassa_store import get_yookassa_payment_intent


def _same_billing_user(left: Any, right: Any) -> bool:
    try:
        a = int(resolve_billing_user_id(int(left or 0)))
        b = int(resolve_billing_user_id(int(right or 0)))
        return a > 0 and b > 0 and a == b
    except Exception:
        return False


def _verified_amount(payment: Dict[str, Any]) -> Decimal:
    amount = payment.get("amount")
    if not isinstance(amount, dict) or str(amount.get("currency") or "").upper() != "RUB":
        raise RuntimeError("YooKassa payment amount or currency is invalid")
    try:
        raw_value = Decimal(str(amount.get("value") or ""))
        value = raw_value.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise RuntimeError("YooKassa payment amount is invalid")
    if raw_value != value:
        raise RuntimeError("YooKassa payment amount precision is invalid")
    if not value.is_finite() or value <= 0:
        raise RuntimeError("YooKassa payment amount must be positive")
    return value


async def read_workspace_payment_status(payment_id: str, *, expected_user_id: int) -> Dict[str, Any]:
    """Read provider status for an already-owned durable intent without mutations."""
    pid = str(payment_id or "").strip()
    uid = int(expected_user_id or 0)
    if not pid:
        raise ValueError("payment_id is required")
    if uid <= 0:
        raise ValueError("expected_user_id is required")

    intent = await asyncio.to_thread(get_yookassa_payment_intent, pid)
    if not intent:
        raise LookupError("Payment was not found")
    owner_id = int(intent.get("user_id") or 0)
    if not _same_billing_user(owner_id, uid):
        raise PermissionError("payment does not belong to this user")

    stored_state = str(intent.get("state") or "").strip().lower()
    base = {
        "ok": True,
        "payment_id": pid,
        "tokens": int(intent.get("tokens") or 0),
        "amount_rub": float(intent.get("amount_rub") or 0),
        "payment_type": str(intent.get("payment_type") or "topup"),
        "plan_code": str(intent.get("plan_code") or ""),
    }
    if stored_state == "applied":
        return {**base, "status": "applied", "provider_status": str(intent.get("provider_status") or "succeeded"), "paid": True}

    provider = await fetch_yookassa_payment(pid, account=intent_account(intent))
    if str(provider.get("id") or "").strip() != pid:
        raise RuntimeError("YooKassa payment id mismatch")

    metadata = provider.get("metadata") if isinstance(provider.get("metadata"), dict) else {}
    provider_uid = metadata.get("user_id")
    if provider_uid not in (None, "") and not _same_billing_user(provider_uid, owner_id):
        raise RuntimeError("YooKassa payment metadata user mismatch")
    provider_tokens = metadata.get("tokens")
    if provider_tokens not in (None, "") and int(provider_tokens) != int(intent.get("tokens") or 0):
        raise RuntimeError("YooKassa payment metadata token mismatch")

    amount = _verified_amount(provider)
    expected_amount = Decimal(str(intent.get("amount_rub") or "0")).quantize(Decimal("0.01"))
    if amount != expected_amount:
        raise RuntimeError("YooKassa payment amount mismatch")

    provider_status = str(provider.get("status") or "pending").strip().lower()
    paid = provider.get("paid") is True
    return {
        **base,
        "status": "succeeded" if provider_status == "succeeded" and paid else provider_status,
        "provider_status": provider_status,
        "paid": paid,
    }
