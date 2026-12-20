"""Read-only provider reconciliation and restricted evidence persistence.

This module never credits tokens or changes payout balances. It only records
fresh, normalized provider observations for the guarded SQL credit path.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from billing_db import supabase
from app.services.tbank_payments import bank_call, matches_order
from yookassa_flow import fetch_yookassa_payment
from yookassa_accounts import intent_account
from yookassa_store import get_yookassa_payment_intent

EVIDENCE_RPC = "record_provider_refund_evidence"


def _kop(value: Any) -> int:
    try:
        amount = Decimal(str(value))
        rounded = amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError("Provider amount is invalid") from exc
    if not amount.is_finite() or amount <= 0 or amount != rounded:
        raise RuntimeError("Provider amount is invalid")
    return int(rounded * 100)


def _refund_kop(value: Any) -> int:
    if value is None:
        return 0
    try:
        amount = Decimal(str(value))
        rounded = amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise RuntimeError("Provider refund amount is invalid") from exc
    if not amount.is_finite() or amount < 0 or amount != rounded:
        raise RuntimeError("Provider refund amount is invalid")
    return int(rounded * 100)


def _write(*, provider: str, payment_id: str, status: str, gross_kop: int,
           refunded_kop: int, provider_updated_at: str | None = None) -> Dict[str, Any]:
    if supabase is None:
        raise RuntimeError("Provider evidence store is unavailable")
    if refunded_kop > gross_kop:
        raise RuntimeError("Provider refund exceeds original payment")
    verified_at = datetime.now(timezone.utc).isoformat()
    result = supabase.rpc(EVIDENCE_RPC, {
        "p_provider": provider,
        "p_payment_id": payment_id,
        "p_provider_status": status,
        "p_currency": "RUB",
        "p_gross_amount_kop": gross_kop,
        "p_refunded_amount_kop": refunded_kop,
        "p_verified_at": verified_at,
        "p_provider_updated_at": provider_updated_at,
    }).execute()
    # PostgREST void RPC may return None; a successful execute is the ACK.
    return {"ok": True, "provider": provider, "payment_id": payment_id,
            "provider_status": status, "gross_amount_kop": gross_kop,
            "refunded_amount_kop": refunded_kop, "verified_at": verified_at}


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
    if not matches_order(proof, order):
        raise RuntimeError("T-Bank provider evidence does not match the stored order")
    status = str(proof.get("Status") or "").strip().upper()
    gross = int(order["amount_kopecks"])
    if status == "CONFIRMED":
        if int(proof["Amount"]) != gross:
            raise RuntimeError("T-Bank confirmed amount differs from original payment")
        refunded = 0
    elif status == "PARTIAL_REFUNDED":
        remaining = int(proof["Amount"])
        if not 0 <= remaining < gross:
            raise RuntimeError("T-Bank partial refund amount is ambiguous")
        refunded = gross - remaining
    elif status in {"REFUNDED", "REVERSED"}:
        refunded = gross
    else:
        refunded = 0
    currency = str(proof.get("Currency", 643)).upper()
    if currency not in {"643", "RUB"}:
        raise RuntimeError("T-Bank currency mismatch")
    return _write(provider="tbank", payment_id=str(order["bank_payment_id"]),
                  status=status, gross_kop=gross, refunded_kop=refunded)


async def refresh_yookassa_evidence(payment_id: str) -> Dict[str, Any]:
    pid = str(payment_id or "").strip()
    if not pid:
        raise ValueError("payment_id is required")
    intent = await __import__("asyncio").to_thread(get_yookassa_payment_intent, pid)
    if not intent:
        raise RuntimeError("YooKassa payment intent was not found")
    account = intent_account(intent)
    payment = await fetch_yookassa_payment(pid, account=account)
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
        refunded = _refund_kop(refund_obj.get("value"))
    status = str(payment.get("status") or "").strip().lower()
    if status not in {"succeeded", "canceled", "pending", "waiting_for_capture"}:
        raise RuntimeError("YooKassa returned an unknown payment status")
    return _write(provider="yookassa", payment_id=pid, status=status,
                  gross_kop=gross, refunded_kop=refunded,
                  provider_updated_at=payment.get("captured_at"))
