"""Nano Banana 3 billing boundary. No production route invokes it yet.

Uses the generic atomic debit RPC already used by the Seedance adapter.
The audited RPC accepts nano_banana_3. Route and worker activation are separate.
No fallback to legacy non-idempotent billing is allowed.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

CHARGE_REASON = "nano_banana_3"
REFUND_REASON = "nano_banana_3_refund"
CHARGE_RPC = "nabex_wan3_charge_once"
REFUND_RPC = "nabex_seedance25_refund_once"
# Verified against SQL Editor export 533 (1) and the PostgreSQL concurrency suite.
CHARGE_RPC_CONTRACT_VERIFIED = True


def require_charge_rpc_contract():
    if not CHARGE_RPC_CONTRACT_VERIFIED:
        raise BillingUnconfirmed("Nano Banana 3 charge reason is not verified against the deployed atomic RPC contract")


class BillingUnconfirmed(RuntimeError):
    """Do not enqueue or refund on an unknown debit outcome."""


class BillingConflict(ValueError):
    """The same request ID was used with different parameters."""


class InsufficientBalance(RuntimeError):
    pass


@dataclass(frozen=True)
class Charge:
    user_id: int
    ref_id: str
    amount: int
    fingerprint: str
    model: str = "nano-banana-3"
    resolution: str = "1K"


def prepare_charge(user_id: int, request_id: str, amount: int, payload: dict) -> Charge:
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("Invalid billing user")
    if type(amount) is not int or amount <= 0:
        raise ValueError("Positive integer tariff required")
    request_uuid = uuid.UUID(str(request_id))
    # Scope the client key to this model and authenticated billing account.
    ref = uuid.uuid5(uuid.NAMESPACE_URL, f"nabex:nano-banana-3:{user_id}:{request_uuid}")
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
    model = str(payload.get("model") or "nano-banana-3").strip()
    resolution = str(settings.get("resolution") or "1K").strip().upper()
    if model != "nano-banana-3" or resolution not in {"1K", "2K", "4K", "8K"}:
        raise ValueError("Invalid Nano Banana 3 billing model or resolution")
    return Charge(user_id, str(ref), amount, fingerprint, model, resolution)


def _rows(db, charge: Charge, reason: str) -> list:
    try:
        rows = db.table("bot_balance_ledger").select("delta_tokens,meta").eq(
            "telegram_user_id", charge.user_id).eq("reason", reason).eq(
            "ref_id", charge.ref_id).limit(2).execute().data
    except Exception as exc:
        raise BillingUnconfirmed("Unable to verify ledger") from exc
    if not isinstance(rows, list) or len(rows) > 1:
        raise BillingUnconfirmed("Unexpected ledger result")
    return rows


def _verified_debit(db, charge: Charge) -> bool:
    rows = _rows(db, charge, CHARGE_REASON)
    if not rows:
        return False
    row = rows[0]
    if not isinstance(row, dict):
        raise BillingUnconfirmed("Invalid debit ledger row")
    meta = row.get("meta")
    if not isinstance(meta, dict):
        raise BillingUnconfirmed("Missing debit metadata")
    if (
        meta.get("request_fingerprint") != charge.fingerprint
        or row.get("delta_tokens") != -charge.amount
        or meta.get("provider") != "kie"
        or meta.get("model") != charge.model
        or meta.get("resolution") != charge.resolution
        or meta.get("origin") != "workspace_image"
    ):
        raise BillingConflict("Request ID already used with different parameters or tariff")
    return True


def charge_once(db, charge: Charge) -> str:
    """Return a verified charge ref, or fail closed.

    The caller must pass the canonical authenticated user ID, server price
    and normalized generation settings, never a client-supplied token cost.
    """
    require_charge_rpc_contract()
    if db is None:
        raise BillingUnconfirmed("Billing unavailable")
    if _rows(db, charge, REFUND_REASON):
        raise BillingConflict("This request was already refunded")
    if _verified_debit(db, charge):
        return charge.ref_id
    try:
        response = db.rpc(CHARGE_RPC, {
            "p_telegram_user_id": charge.user_id,
            "p_amount": charge.amount,
            "p_reason": CHARGE_REASON,
            "p_ref_id": charge.ref_id,
            "p_meta": {"provider": "kie", "model": charge.model, "resolution": charge.resolution,
                       "origin": "workspace_image", "request_fingerprint": charge.fingerprint},
            "p_ledger_id": str(uuid.uuid5(uuid.UUID(charge.ref_id), "debit")),
        }).execute()
    except Exception as exc:
        # A transport error is not proof of failure. Verify before deciding.
        if _verified_debit(db, charge):
            if _rows(db, charge, REFUND_REASON):
                raise BillingConflict("This request was already refunded") from exc
            return charge.ref_id
        if re.search(r"(?:WAN3|SEEDANCE25)_INSUFFICIENT_BALANCE\s*:\s*\d+\s*:\s*\d+", str(exc), re.I):
            raise InsufficientBalance("Insufficient balance") from exc
        raise BillingUnconfirmed("Atomic debit outcome unknown; do not generate or refund") from exc
    # RPC output alone is insufficient proof of the committed debit.
    if not _verified_debit(db, charge):
        raise BillingUnconfirmed("Debit not confirmed in ledger")
    if _rows(db, charge, REFUND_REASON):
        raise BillingConflict("This request was already refunded")
    return charge.ref_id



def _verified_refund(db, charge: Charge) -> bool:
    rows = _rows(db, charge, REFUND_REASON)
    if not rows:
        return False
    row = rows[0]
    if not isinstance(row, dict):
        raise BillingUnconfirmed("Invalid refund ledger row")
    meta = row.get("meta")
    if (
        row.get("delta_tokens") != charge.amount
        or not isinstance(meta, dict)
        or meta.get("request_fingerprint") != charge.fingerprint
        or meta.get("provider") != "kie"
        or meta.get("model") != charge.model
        or meta.get("resolution") != charge.resolution
        or meta.get("origin") != "workspace_image"
    ):
        raise BillingConflict("Refund ledger does not match the original Nano Banana 3 charge")
    return True


def _rpc_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, list) and len(value) == 1:
        return _rpc_bool(value[0])
    if isinstance(value, dict):
        for key in (REFUND_RPC, "result", "ok", "refunded"):
            if key in value:
                return _rpc_bool(value[key])
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "t", "1", "yes"}:
            return True
        if lowered in {"false", "f", "0", "no"}:
            return False
    raise BillingUnconfirmed("Atomic refund RPC returned an invalid response")


def refund_once(db, charge: Charge, *, meta: dict | None = None) -> bool:
    """Refund one verified NB3 debit through the existing generic atomic refund RPC.

    The saved SQL contract accepts a caller-supplied reason/ref pair. This wrapper
    independently verifies the exact original debit and the resulting refund
    ledger row; it never falls back to a non-atomic balance update.
    """
    if db is None:
        raise BillingUnconfirmed("Billing unavailable")
    if not _verified_debit(db, charge):
        raise BillingUnconfirmed("Original Nano Banana 3 debit is not confirmed")
    if _verified_refund(db, charge):
        return False

    refund_meta = dict(meta or {})
    refund_meta.update({
        "provider": "kie",
        "model": charge.model,
        "resolution": charge.resolution,
        "origin": "workspace_image",
        "request_fingerprint": charge.fingerprint,
    })
    ledger_id = str(uuid.uuid5(uuid.UUID(charge.ref_id), "refund"))
    try:
        response = db.rpc(REFUND_RPC, {
            "p_telegram_user_id": charge.user_id,
            "p_amount": charge.amount,
            "p_reason": REFUND_REASON,
            "p_ref_id": charge.ref_id,
            "p_meta": refund_meta,
            "p_ledger_id": ledger_id,
        }).execute()
        rpc_result = _rpc_bool(getattr(response, "data", response))
    except Exception as exc:
        # The HTTP response may be lost after PostgreSQL commits. Only the exact
        # positive ledger row with the original fingerprint can settle that case.
        try:
            if _verified_refund(db, charge):
                return True
        except Exception as verify_exc:
            raise BillingUnconfirmed("Refund outcome unknown and ledger verification failed") from verify_exc
        raise BillingUnconfirmed("Atomic refund outcome unknown; keep the generation closed") from exc

    if not _verified_refund(db, charge):
        raise BillingUnconfirmed("Refund RPC did not produce a verified ledger row")
    return rpc_result


def verify_existing_charge(db, charge: Charge) -> None:
    """Read-only worker gate: never submit a refunded or unverified debit."""
    if db is None or not _verified_debit(db, charge):
        raise BillingUnconfirmed("Debit not confirmed")
    if _rows(db, charge, REFUND_REASON):
        raise BillingConflict("This request was already refunded")
