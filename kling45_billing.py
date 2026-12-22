from __future__ import annotations

import re
import uuid
from typing import Any, Dict, Optional
from uuid import uuid4

from billing_db import resolve_billing_user_id, supabase
from seedance25_billing import refund_seedance25_once

KLING45_CHARGE_RPC = "nabex_wan3_charge_once"
KLING45_CHARGE_REASON = "kling45_video"
KLING45_REFUND_REASON = "kling45_video_refund"


class Kling45InsufficientBalanceError(RuntimeError):
    def __init__(self, balance: int, required: int):
        self.balance = max(0, int(balance or 0))
        self.required = max(0, int(required or 0))
        super().__init__(f"Insufficient balance: have {self.balance}, need {self.required}")


class Kling45ChargeVerificationError(RuntimeError):
    """The RPC response was successful but the exact ledger debit could not be verified."""


def _payload(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list) and value:
        return _payload(value[0])
    return {}


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(str(value or "").strip()))
    except Exception as exc:
        raise ValueError("Kling 4.5 billing reference must be a UUID") from exc


def _verified_charge_row(user_id: int, tokens: int, ref_id: str) -> Optional[Dict[str, Any]]:
    """Confirm exactly one matching debit before treating a charge as settled."""
    if supabase is None:
        raise RuntimeError("Kling 4.5 ledger verification is unavailable")
    response = (
        supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta")
        .eq("telegram_user_id", int(user_id))
        .eq("reason", KLING45_CHARGE_REASON)
        .eq("ref_id", str(ref_id))
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None)
    if not isinstance(rows, list) or len(rows) > 1:
        raise RuntimeError("Kling 4.5 charge ledger result is missing, malformed or ambiguous")
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        raise RuntimeError("Kling 4.5 charge ledger row is malformed")
    try:
        row_user = int(row.get("telegram_user_id"))
        delta = int(row.get("delta_tokens"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Kling 4.5 charge ledger identity or amount is malformed") from exc
    meta = row.get("meta")
    if (
        row_user != int(user_id)
        or row.get("reason") != KLING45_CHARGE_REASON
        or str(row.get("ref_id") or "") != str(ref_id)
        or delta != -int(tokens)
        or not isinstance(meta, dict)
        or meta.get("provider_kind") != "kling45"
    ):
        raise RuntimeError("Kling 4.5 charge ledger does not match the requested debit")
    if not str(row.get("id") or "").strip():
        raise RuntimeError("Kling 4.5 charge ledger row has no id")
    return row


def charge_kling45_once(
    user_id: int,
    tokens: int,
    *,
    ref_id: str,
    meta: Optional[Dict[str, Any]] = None,
    attempts: int = 3,
) -> Dict[str, Any]:
    """Call the shared atomic charge RPC; the kling45 reason must be allowlisted there."""
    amount = int(tokens or 0)
    if amount <= 0:
        raise ValueError("Kling 4.5 charge must be positive")
    if supabase is None:
        raise RuntimeError("Supabase billing client is unavailable; Kling 4.5 charge refused")
    ref = _uuid(ref_id)
    uid = int(resolve_billing_user_id(int(user_id)))
    details = dict(meta or {})
    details["provider_kind"] = "kling45"
    max_attempts = max(1, min(int(attempts or 3), 5))
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            response = supabase.rpc(
                KLING45_CHARGE_RPC,
                {
                    "p_telegram_user_id": uid,
                    "p_amount": amount,
                    "p_reason": KLING45_CHARGE_REASON,
                    "p_ref_id": ref,
                    "p_meta": details,
                    "p_ledger_id": str(uuid4()),
                },
            ).execute()
            data = _payload(getattr(response, "data", response))
            if not data or data.get("ok") is not True:
                raise RuntimeError("Kling 4.5 atomic charge returned an invalid response")
            try:
                row = _verified_charge_row(uid, amount, ref)
            except Exception as verify_exc:
                raise Kling45ChargeVerificationError(str(verify_exc)) from verify_exc
            if row is None:
                raise Kling45ChargeVerificationError(
                    "Kling 4.5 RPC returned success without a confirmed ledger debit; outcome is unconfirmed"
                )
            return {
                "ok": True,
                "charged": bool(data.get("charged")),
                "already_charged": bool(data.get("already_charged")),
                "ledger_id": str(row["id"]),
                "balance_tokens": int(data.get("balance_tokens") or 0),
                "telegram_user_id": uid,
            }
        except Kling45ChargeVerificationError:
            # The RPC returned success; do not retry or obscure a ledger mismatch.
            raise
        except Exception as exc:
            match = re.search(r"(?:WAN3|KLING45)_INSUFFICIENT_BALANCE\s*:\s*(\d+)\s*:\s*(\d+)", str(exc), re.I)
            if match:
                raise Kling45InsufficientBalanceError(int(match.group(1)), int(match.group(2))) from exc
            last_error = exc
            error_text = str(exc).lower()
            if (
                "wan3_invalid_reason" in error_text
                or "kling45_invalid_reason" in error_text
                or ("charge reason" in error_text and any(word in error_text for word in ("unsupported", "invalid", "not allowed", "not permitted")))
                or "unsupported reason" in error_text
            ):
                raise RuntimeError("Kling 4.5 charge reason is not enabled in the database RPC; keep generation disabled") from exc
            # A lost RPC response is safe to reconcile only by the exact debit
            # row. Never treat a generic response or a reason/ref-only match as
            # proof that the user's balance was changed correctly.
            try:
                row = _verified_charge_row(uid, amount, ref)
            except Exception as verify_exc:
                raise RuntimeError("Kling 4.5 debit outcome is unconfirmed; block retry and reconcile") from verify_exc
            if row is not None:
                return {
                    "ok": True,
                    "charged": False,
                    "already_charged": True,
                    "ledger_id": str(row["id"]),
                    "balance_tokens": 0,
                    "telegram_user_id": uid,
                }
            if attempt < max_attempts:
                continue
    raise RuntimeError(f"Kling 4.5 atomic charge failed: {type(last_error).__name__}") from last_error


def refund_kling45_once(
    user_id: int,
    tokens: int,
    *,
    ref_id: str,
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """Refund only the exact original Kling 4.5 debit, idempotently."""
    amount = int(tokens or 0)
    if amount <= 0:
        raise ValueError("Kling 4.5 refund must be positive")
    result = refund_seedance25_once(
        int(user_id),
        amount,
        reason=KLING45_REFUND_REASON,
        ref_id=_uuid(ref_id),
        meta={**dict(meta or {}), "provider_kind": "kling45"},
    )
    # refund_seedance25_once verifies the exact existing credit before returning
    # False for an idempotent replay. Both True (new credit) and False (already
    # credited) mean settlement is confirmed; missing/mismatched rows raise.
    if result is True or result is False:
        return True
    raise RuntimeError("Kling 4.5 refund outcome is unconfirmed")


def _get_kling45_task_row(user_id: int, ref_id: str) -> Optional[Dict[str, Any]]:
    """Load exactly one task row belonging to this canonical user and provider."""
    if supabase is None:
        raise RuntimeError("Supabase billing client is unavailable; taskId lookup refused")
    uid = int(resolve_billing_user_id(int(user_id)))
    ref = _uuid(ref_id)
    response = (
        supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta")
        .eq("telegram_user_id", uid)
        .eq("reason", KLING45_CHARGE_REASON)
        .eq("ref_id", ref)
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None)
    if not isinstance(rows, list) or len(rows) > 1:
        raise RuntimeError("Kling 4.5 source debit is missing, malformed or ambiguous")
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        raise RuntimeError("Kling 4.5 source debit row is malformed")
    try:
        row_user = int(row.get("telegram_user_id"))
        delta = int(row.get("delta_tokens"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Kling 4.5 source debit identity or amount is malformed") from exc
    meta = row.get("meta")
    if (
        row_user != uid
        or row.get("reason") != KLING45_CHARGE_REASON
        or str(row.get("ref_id") or "") != ref
        or delta >= 0
        or not isinstance(meta, dict)
        or meta.get("provider_kind") != "kling45"
        or not str(row.get("id") or "").strip()
    ):
        raise RuntimeError("Kling 4.5 source debit does not match the requested user/provider")
    return row


def persist_kling45_task_id(user_id: int, ref_id: str, task_id: str) -> bool:
    """Persist the provider taskId only into the exact user's confirmed Kling 4.5 debit."""
    if supabase is None:
        raise RuntimeError("Supabase billing client is unavailable; taskId persistence refused")
    task = str(task_id or "").strip()
    if not task:
        raise ValueError("Kling 4.5 provider taskId is required")
    row = _get_kling45_task_row(user_id, ref_id)
    if row is None:
        raise RuntimeError("Kling 4.5 source debit is missing; taskId not persisted")
    meta = row["meta"]
    existing = str(meta.get("provider_task_id") or "").strip()
    if existing and existing != task:
        raise RuntimeError("Kling 4.5 source debit already references a different provider task")
    merged = {**meta, "provider_task_id": task, "kling45_task_id_saved": True}
    updated = (
        supabase.table("bot_balance_ledger")
        .update({"meta": merged})
        .eq("id", row["id"])
        .eq("telegram_user_id", int(resolve_billing_user_id(int(user_id))))
        .execute()
    )
    if not getattr(updated, "data", None):
        check = (
            supabase.table("bot_balance_ledger")
            .select("meta")
            .eq("id", row["id"])
            .eq("telegram_user_id", int(resolve_billing_user_id(int(user_id))))
            .limit(1)
            .execute()
        )
        saved_rows = getattr(check, "data", None)
        if not isinstance(saved_rows, list) or len(saved_rows) != 1:
            raise RuntimeError("Kling 4.5 provider taskId persistence could not be verified")
        saved_meta = saved_rows[0].get("meta") if isinstance(saved_rows[0].get("meta"), dict) else {}
        if str(saved_meta.get("provider_task_id") or "").strip() != task:
            raise RuntimeError("Kling 4.5 provider taskId was not durably persisted")
    return True


def load_kling45_task_id(user_id: int, ref_id: str) -> str:
    row = _get_kling45_task_row(user_id, ref_id)
    if row is None:
        return ""
    return str(row["meta"].get("provider_task_id") or "").strip()


def verify_kling45_source_charge(user_id: int, tokens: int, ref_id: str) -> None:
    uid = int(resolve_billing_user_id(int(user_id)))
    if int(tokens) <= 0 or _verified_charge_row(uid, int(tokens), _uuid(ref_id)) is None:
        raise RuntimeError("Kling 4.5 exact source debit is not confirmed; provider call refused")
