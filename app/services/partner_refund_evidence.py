"""Read-only provider reconciliation and restricted evidence persistence.

This module never credits tokens or changes payout balances. It only records
fresh, normalized provider observations for the guarded SQL credit path.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from billing_db import supabase
from app.services.tbank_payments import bank_call, matches_order
from yookassa_flow import fetch_yookassa_payment
from yookassa_accounts import intent_account
from yookassa_store import get_yookassa_payment_intent


def _kop(value: Any, *, allow_zero: bool = False) -> int:
    try:
        amount = Decimal(str(value))
        rounded = amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError("Provider amount is invalid") from exc
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero) or amount != rounded:
        raise RuntimeError("Provider amount is invalid")
    return int(rounded * 100)


def _write(*, provider: str, payment_id: str, status: str, gross_kop: int,
           refunded_kop: int, refund_detected: bool | None = None,
           provider_updated_at: str | None = None) -> Dict[str, Any]:
    if supabase is None:
        raise RuntimeError("Provider evidence store is unavailable")
    if refunded_kop > gross_kop:
        raise RuntimeError("Provider refund exceeds original payment")
    detected = bool(refunded_kop > 0) if refund_detected is None else bool(refund_detected or refunded_kop > 0)
    if status.strip().upper() in {"PARTIAL_REFUNDED", "PARTIAL_REVERSED", "REFUNDED", "REVERSED"}:
        detected = True
    verified_at = datetime.now(timezone.utc).isoformat()
    supabase.rpc("nabex_record_provider_refund_evidence", {
        "p_provider": provider,
        "p_payment_id": payment_id,
        "p_provider_status": status,
        "p_currency": "RUB",
        "p_gross_amount_kop": gross_kop,
        "p_refunded_amount_kop": refunded_kop,
        "p_refund_detected": detected,
        "p_verified_at": verified_at,
        "p_provider_updated_at": provider_updated_at,
    }).execute()
    return {"ok": True, "provider": provider, "payment_id": payment_id,
            "provider_status": status, "gross_amount_kop": gross_kop,
            "refunded_amount_kop": refunded_kop, "refund_detected": detected,
            "verified_at": verified_at}


async def refresh_tbank_evidence(order_id: str) -> Dict[str, Any]:
    if supabase is None:
        raise RuntimeError("Provider evidence store is unavailable")
    rows = (supabase.table("nabex_tbank_orders")
            .select("id,bank_payment_id,terminal_key,amount_kopecks,state")
            .eq("id", str(order_id)).limit(1).execute().data or [])
    if len(rows) != 1:
        raise RuntimeError("T-Bank order was not found uniquely")
    order = rows[0]
    proof = await bank_call("GetState", {"PaymentId": str(order["bank_payment_id"])})
    if not matches_order(proof, order, refund_audit=True):
        raise RuntimeError("T-Bank provider evidence does not match the stored order")
    status = str(proof.get("Status") or "").strip().upper()
    gross = int(order["amount_kopecks"])
    if status == "CONFIRMED":
        if int(proof["Amount"]) != gross:
            raise RuntimeError("T-Bank confirmed amount differs from original payment")
        refunded = 0
    elif status in {"PARTIAL_REFUNDED", "PARTIAL_REVERSED"}:
        # GetState establishes a partial-refund/reversal status, but this
        # response is not treated as an authoritative refunded-amount ledger.
        # Record the detection flag without inventing an exact amount.
        refunded = 0
    elif status in {"REFUNDED", "REVERSED"}:
        refunded = gross
    else:
        refunded = 0
    # The configured T-Bank terminal and NABEX order amounts are RUB-only.
    # GetState responses may omit Currency; in that case use the terminal default
    # (643/RUB), matching the existing payment identity validator.
    if str(proof.get("Currency", 643)).upper() not in {"643", "RUB"}:
        raise RuntimeError("T-Bank currency mismatch")
    return _write(provider="tbank", payment_id=str(order["bank_payment_id"]),
                  status=status, gross_kop=gross, refunded_kop=refunded,
                  refund_detected=status in {"PARTIAL_REFUNDED", "PARTIAL_REVERSED", "REFUNDED", "REVERSED"})


async def refresh_yookassa_evidence(payment_id: str) -> Dict[str, Any]:
    pid = str(payment_id or "").strip()
    if not pid:
        raise ValueError("payment_id is required")
    intent = await asyncio.to_thread(get_yookassa_payment_intent, pid)
    if not intent:
        raise RuntimeError("YooKassa payment intent was not found")
    payment = await fetch_yookassa_payment(pid, account=intent_account(intent))
    if str(payment.get("id") or "").strip() != pid:
        raise RuntimeError("YooKassa payment ID mismatch")
    amount = payment.get("amount")
    if not isinstance(amount, dict) or str(amount.get("currency") or "").upper() != "RUB":
        raise RuntimeError("YooKassa payment currency is missing or invalid")
    gross = _kop(amount.get("value"))
    if gross != _kop(intent.get("amount_rub")):
        raise RuntimeError("YooKassa provider amount differs from stored intent")
    refund_obj = payment.get("refunded_amount")
    if refund_obj is None:
        refunded = 0
    else:
        if not isinstance(refund_obj, dict) or str(refund_obj.get("currency") or "").upper() != "RUB":
            raise RuntimeError("YooKassa refund currency is missing or invalid")
        refunded = _kop(refund_obj.get("value"), allow_zero=True)
    status = str(payment.get("status") or "").strip().lower()
    if status not in {"succeeded", "canceled", "pending", "waiting_for_capture"}:
        raise RuntimeError("YooKassa returned an unknown payment status")
    return _write(provider="yookassa", payment_id=pid, status=status,
                  gross_kop=gross, refunded_kop=refunded,
                  provider_updated_at=payment.get("captured_at"))


async def refresh_due_partner_token_evidence(limit: int = 100) -> Dict[str, Any]:
    """Refresh old/missing provider evidence for token purchases; never credits tokens."""
    enabled = os.getenv("PARTNER_TOKEN_REFUND_AUDIT_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    mode = os.getenv("PARTNER_REWARDS_MODE", "rub").strip().lower()
    if not enabled or mode != "tokens":
        return {"ok": True, "enabled": False, "checked": 0, "refreshed": 0, "failed": 0}
    if supabase is None:
        raise RuntimeError("Provider evidence store is unavailable")

    batch_size = max(1, min(int(limit or 100), 500))
    response = await asyncio.to_thread(
        lambda: supabase.rpc(
            "nabex_list_partner_token_payments_for_refund_audit",
            {"p_limit": batch_size},
        ).execute()
    )
    rows = getattr(response, "data", None) or []
    refreshed = 0
    failed = 0
    errors = []
    for row in rows:
        provider = str(row.get("provider") or "").strip().lower()
        payment_id = str(row.get("payment_id") or "").strip()
        try:
            if not payment_id:
                raise RuntimeError("Payment ID is missing from refund audit queue")
            if provider == "tbank":
                order_id = str(row.get("order_id") or "").strip()
                if not order_id:
                    raise RuntimeError("T-Bank order ID is missing from refund audit queue")
                await refresh_tbank_evidence(order_id)
            elif provider == "yookassa":
                await refresh_yookassa_evidence(payment_id)
            else:
                raise RuntimeError("Unsupported provider in refund audit queue")
            refreshed += 1
        except Exception as exc:
            failed += 1
            errors.append({
                "provider": provider,
                "payment_id": payment_id,
                "error": type(exc).__name__,
            })
            logging.exception("Partner token refund evidence refresh failed for %s", provider or "unknown")

    return {
        "ok": failed == 0,
        "enabled": True,
        "checked": len(rows),
        "refreshed": refreshed,
        "failed": failed,
        "errors": errors[:20],
    }
