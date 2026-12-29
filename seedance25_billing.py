from __future__ import annotations

import re
import time
import uuid
from typing import Any, Dict, Optional
from uuid import uuid4

from billing_db import resolve_billing_user_id, supabase


SEEDANCE25_REFUND_RPC = "nabex_seedance25_refund_once"
# The already deployed Wan 3.0 RPC is transactionally generic: the caller
# supplies p_reason, p_ref_id and p_meta. Reusing that existing RPC gives
# Seedance 2.5 the same atomic balance-row lock and idempotent charge boundary
# without adding a worker or requiring another database migration.
SEEDANCE25_CHARGE_RPC = "nabex_wan3_charge_once"
SEEDANCE25_CHARGE_REASON = "seedance25_video"


class Seedance25InsufficientBalanceError(RuntimeError):
    def __init__(self, balance: int, required: int):
        self.balance = max(0, int(balance or 0))
        self.required = max(0, int(required or 0))
        super().__init__(f"Insufficient balance: have {self.balance}, need {self.required}")


def _rpc_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, list):
        if not value:
            return False
        return _rpc_bool(value[0])
    if isinstance(value, dict):
        for key in (SEEDANCE25_REFUND_RPC, "result", "ok", "refunded"):
            if key in value:
                return _rpc_bool(value.get(key))
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "t", "yes"}
    return bool(value)


def _rpc_payload(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list) and value:
        return _rpc_payload(value[0])
    return {}


def charge_seedance25_once(
    user_id: int,
    amount_tokens: int,
    *,
    ref_id: str,
    meta: Dict[str, Any] | None = None,
    attempts: int = 3,
) -> Dict[str, Any]:
    """Atomically and idempotently debit a Seedance 2.5 generation.

    The same stable ref_id is retried after an ambiguous transport failure. If
    PostgreSQL committed the first call but the HTTP response was lost, the next
    call returns ``already_charged`` instead of debiting the user twice.
    """
    amount = int(amount_tokens or 0)
    if amount <= 0:
        raise ValueError("Seedance 2.5 charge tokens must be positive")
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot execute Seedance 2.5 atomic charge")

    ref_text = str(ref_id or "").strip()
    if not ref_text:
        raise ValueError("Seedance 2.5 atomic charge requires ref_id")
    try:
        ref_uuid = str(uuid.UUID(ref_text))
    except Exception as exc:
        raise ValueError(f"Seedance 2.5 charge ref_id must be UUID: {ref_text}") from exc

    uid = int(resolve_billing_user_id(int(user_id)))
    charge_meta = dict(meta or {})
    charge_meta.setdefault("provider_kind", "seedance25")
    last_exc: Exception | None = None
    max_attempts = max(1, min(int(attempts or 3), 5))

    for attempt in range(1, max_attempts + 1):
        try:
            response = supabase.rpc(
                SEEDANCE25_CHARGE_RPC,
                {
                    "p_telegram_user_id": uid,
                    "p_amount": amount,
                    "p_reason": SEEDANCE25_CHARGE_REASON,
                    "p_ref_id": ref_uuid,
                    "p_meta": charge_meta,
                    "p_ledger_id": str(uuid4()),
                },
            ).execute()
            data = _rpc_payload(getattr(response, "data", response))
            if not data or not bool(data.get("ok")):
                raise RuntimeError(f"Seedance 2.5 atomic charge returned an invalid response: {data!r}")
            return {
                "ok": True,
                "charged": bool(data.get("charged")),
                "already_charged": bool(data.get("already_charged")),
                "ledger_id": str(data.get("ledger_id") or ""),
                "balance_tokens": int(data.get("balance_tokens") or 0),
                "telegram_user_id": int(data.get("telegram_user_id") or uid),
            }
        except Exception as exc:
            text = str(exc)
            match = re.search(
                r"(?:WAN3|SEEDANCE25)_INSUFFICIENT_BALANCE\s*:\s*(\d+)\s*:\s*(\d+)",
                text,
                re.IGNORECASE,
            )
            if match:
                raise Seedance25InsufficientBalanceError(int(match.group(1)), int(match.group(2))) from exc
            lowered = text.lower()
            if SEEDANCE25_CHARGE_RPC in lowered and ("not found" in lowered or "does not exist" in lowered):
                raise RuntimeError(
                    "Atomic billing RPC nabex_wan3_charge_once is not installed; "
                    "the existing Wan 3.0 billing migration must be present"
                ) from exc
            last_exc = exc
            if attempt < max_attempts:
                time.sleep(min(2.0, 0.5 * attempt))

    raise RuntimeError(
        f"Seedance 2.5 atomic charge failed after {max_attempts} attempts: {last_exc}"
    ) from last_exc


# The generic PostgreSQL refund RPC is shared by several model surfaces.
# Keep the application boundary equally strict: every accepted refund reason
# must map to exactly one original debit reason before the RPC can credit a balance.
REFUND_SOURCE_REASON_BY_REFUND_REASON = {
    "seedance25_video_refund": "seedance25_video",
    "wan3_video_refund": "wan3_video",
    "gpt_image_26_flare_refund": "gpt_image_26_flare",
    "gpt_image_26_sunburst_refund": "gpt_image_26_sunburst",
    "happywan_video_refund": "happywan_video",
    "kling45_video_refund": "kling45_video",
    "nano_banana_3_refund": "nano_banana_3",
    "kling45_video_refund": "kling45_video",
}


def _get_charge_ledger_row(user_id: int, charge_reason: str, ref_uuid: str) -> Optional[Dict[str, Any]]:
    """Read one exact source debit; reject ambiguous or malformed ledger results."""
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot verify original token debit")
    response = (
        supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta")
        .eq("telegram_user_id", int(user_id))
        .eq("reason", str(charge_reason))
        .eq("ref_id", str(ref_uuid))
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None)
    if not isinstance(rows, list):
        raise RuntimeError(f"Charge ledger lookup returned an invalid result for ref_id={ref_uuid}")
    if len(rows) > 1:
        raise RuntimeError(f"Multiple source charge rows found for ref_id={ref_uuid}")
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        raise RuntimeError(f"Charge ledger row is malformed for ref_id={ref_uuid}")
    return row


def _get_refund_ledger_row(user_id: int, refund_reason: str, ref_uuid: str) -> Optional[Dict[str, Any]]:
    """Read one exact refund credit; reject missing, duplicate, or malformed rows."""
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot verify refund ledger")
    response = (
        supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta")
        .eq("telegram_user_id", int(user_id))
        .eq("reason", str(refund_reason))
        .eq("ref_id", str(ref_uuid))
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None)
    if not isinstance(rows, list):
        raise RuntimeError(f"Refund ledger lookup returned an invalid result for ref_id={ref_uuid}")
    if len(rows) > 1:
        raise RuntimeError(f"Multiple refund ledger rows found for ref_id={ref_uuid}")
    if not rows:
        return None
    row = rows[0]
    if not isinstance(row, dict):
        raise RuntimeError(f"Refund ledger row is malformed for ref_id={ref_uuid}")
    return row


def _validate_refund_source_charge(
    *,
    user_id: int,
    amount_tokens: int,
    refund_reason: str,
    ref_uuid: str,
    refund_meta: Dict[str, Any],
) -> Dict[str, Any]:
    charge_reason = REFUND_SOURCE_REASON_BY_REFUND_REASON.get(str(refund_reason or "").strip())
    if not charge_reason:
        raise ValueError(f"Unsupported atomic refund reason: {refund_reason!r}")

    row = _get_charge_ledger_row(int(user_id), charge_reason, ref_uuid)
    if row is None:
        raise RuntimeError(
            f"Original charge {charge_reason} is not confirmed for ref_id={ref_uuid}; refund refused"
        )

    try:
        row_user_id = int(row.get("telegram_user_id"))
        delta = int(row.get("delta_tokens"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Original charge ledger is malformed for ref_id={ref_uuid}") from exc

    if row_user_id != int(user_id) or row.get("reason") != charge_reason or str(row.get("ref_id") or "") != ref_uuid:
        raise RuntimeError(f"Original charge identity does not match refund for ref_id={ref_uuid}")
    if delta >= 0 or abs(delta) != int(amount_tokens):
        raise RuntimeError(
            f"Refund amount does not match the original debit for ref_id={ref_uuid}: "
            f"requested={int(amount_tokens)}, charged={abs(delta) if delta < 0 else 0}"
        )

    # When a caller supplies identifying metadata, it must agree with the source
    # debit. Missing optional fields are not inferred or fabricated.
    charge_meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    for key in ("provider", "provider_kind", "model", "resolution", "request_fingerprint"):
        if key in refund_meta and key in charge_meta and refund_meta[key] != charge_meta[key]:
            raise RuntimeError(
                f"Refund metadata field {key!r} does not match original charge for ref_id={ref_uuid}"
            )
    return row


def get_seedance25_charge_amount(user_id: int, *, ref_id: str) -> Optional[int]:
    """Return the exact committed Seedance 2.5 debit for a stable ref.

    None is a positive database answer that no charge exists. Transport,
    duplicate-row, and malformed-ledger failures raise instead.
    """
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot reconcile Seedance 2.5 charge")
    ref_text = str(ref_id or "").strip()
    if not ref_text:
        raise ValueError("Seedance 2.5 charge lookup requires ref_id")
    try:
        ref_uuid = str(uuid.UUID(ref_text))
    except Exception as exc:
        raise ValueError(f"Seedance 2.5 charge ref_id must be UUID: {ref_text}") from exc

    uid = int(resolve_billing_user_id(int(user_id)))
    row = _get_charge_ledger_row(uid, SEEDANCE25_CHARGE_REASON, ref_uuid)
    if row is None:
        return None
    try:
        delta = int(row.get("delta_tokens"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Seedance 2.5 charge ledger is malformed for ref_id={ref_uuid}") from exc
    if delta >= 0:
        raise RuntimeError(
            f"Seedance 2.5 charge ledger has non-debit delta={delta} for ref_id={ref_uuid}"
        )
    return abs(delta)


def refund_seedance25_once(
    user_id: int,
    amount_tokens: int,
    *,
    reason: str,
    ref_id: str,
    meta: Dict[str, Any] | None = None,
) -> bool:
    """Refund only the exact, confirmed source debit through the atomic RPC.

    The shared database RPC serializes duplicate credits and writes the balance
    and refund ledger in one transaction. This application guard additionally
    verifies the canonical user, source charge reason, stable ref_id, exact
    debit amount, and any identifying metadata supplied by the caller before
    allowing the RPC to run.
    """
    amount = int(amount_tokens or 0)
    if amount <= 0:
        return False
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot execute Seedance 2.5 atomic refund")

    ref_text = str(ref_id or "").strip()
    if not ref_text:
        raise ValueError("Seedance 2.5 atomic refund requires ref_id")
    try:
        ref_uuid = str(uuid.UUID(ref_text))
    except Exception as exc:
        raise ValueError(f"Seedance 2.5 refund ref_id must be UUID: {ref_text}") from exc

    refund_reason = str(reason or "seedance25_video_refund").strip()
    uid = int(resolve_billing_user_id(int(user_id)))
    refund_meta = dict(meta or {})
    _validate_refund_source_charge(
        user_id=uid,
        amount_tokens=amount,
        refund_reason=refund_reason,
        ref_uuid=ref_uuid,
        refund_meta=refund_meta,
    )

    ledger_id = str(uuid4())
    response = supabase.rpc(
        SEEDANCE25_REFUND_RPC,
        {
            "p_telegram_user_id": uid,
            "p_amount": amount,
            "p_reason": refund_reason,
            "p_ref_id": ref_uuid,
            "p_meta": refund_meta,
            "p_ledger_id": ledger_id,
        },
    ).execute()
    rpc_result = _rpc_bool(getattr(response, "data", response))

    # A false RPC result is an idempotent replay only when the exact positive
    # credit is already present for this same canonical user and source ref.
    # Never accept a reason/ref-only match: that could hide a wrong-user or
    # wrong-amount refund created by an older caller.
    refund_row = _get_refund_ledger_row(uid, refund_reason, ref_uuid)
    if refund_row is None:
        raise RuntimeError(f"Atomic refund RPC did not confirm a ledger row for ref_id={ref_uuid}")
    try:
        refund_user_id = int(refund_row.get("telegram_user_id"))
        refund_delta = int(refund_row.get("delta_tokens"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Refund ledger row is malformed for ref_id={ref_uuid}") from exc

    if (
        refund_user_id != uid
        or refund_row.get("reason") != refund_reason
        or str(refund_row.get("ref_id") or "") != ref_uuid
    ):
        raise RuntimeError(f"Refund ledger identity does not match request for ref_id={ref_uuid}")
    if refund_delta != amount:
        raise RuntimeError(
            f"Refund ledger amount does not match request for ref_id={ref_uuid}: "
            f"requested={amount}, recorded={refund_delta}"
        )

    stored_refund_meta = refund_row.get("meta")
    if not isinstance(stored_refund_meta, dict):
        raise RuntimeError(f"Refund ledger metadata is malformed for ref_id={ref_uuid}")
    for key in ("provider", "provider_kind", "model", "resolution", "request_fingerprint"):
        if key in refund_meta and key in stored_refund_meta and refund_meta[key] != stored_refund_meta[key]:
            raise RuntimeError(
                f"Refund ledger metadata field {key!r} does not match request for ref_id={ref_uuid}"
            )
    return rpc_result
