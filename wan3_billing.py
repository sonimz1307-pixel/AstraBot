from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import uuid
from typing import Any, Dict, List, Optional
from uuid import uuid4

from billing_db import ledger_ref_exists, resolve_billing_user_id, supabase
from seedance25_billing import REFUND_SOURCE_REASON_BY_REFUND_REASON, refund_seedance25_once


WAN3_CHARGE_REASON = "wan3_video"
WAN3_DEFAULT_REFUND_REASON = "wan3_video_refund"
WAN3_CHARGE_RPC = "nabex_wan3_charge_once"


class Wan3InsufficientBalanceError(RuntimeError):
    def __init__(self, balance: int, required: int):
        self.balance = max(0, int(balance or 0))
        self.required = max(0, int(required or 0))
        super().__init__(f"Insufficient balance: have {self.balance}, need {self.required}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _rpc_payload(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list) and value:
        return _rpc_payload(value[0])
    return {}


def _wan3_charge_uuid(ref_id: str) -> str:
    ref = str(ref_id or "").strip()
    if not ref:
        raise ValueError("Wan 3.0 atomic charge requires charge_ref_id")
    try:
        return str(uuid.UUID(ref))
    except Exception as exc:
        raise ValueError(f"Wan 3.0 charge_ref_id must be UUID: {ref}") from exc


def charge_wan3_once(
    user_id: int,
    tokens: int,
    *,
    ref_id: str,
    reason: str = WAN3_CHARGE_REASON,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically debit Wan 3.0 tokens and write the charge ledger row.

    This RPC is the V5 money boundary. PostgreSQL locks the canonical balance row,
    checks funds, debits it and inserts ``bot_balance_ledger`` in one transaction.
    The operation is idempotent for the supplied ``(reason, ref_id)`` pair.

    There is intentionally no fallback to ``billing_db.add_tokens``: deploying V5
    application code without the V5 SQL must fail closed rather than re-introduce
    the non-transactional charge race that V5 is designed to remove.
    """
    amount = int(tokens or 0)
    if amount <= 0:
        raise ValueError("Wan 3.0 charge tokens must be positive")
    if supabase is None:
        raise RuntimeError("Supabase disabled: cannot execute Wan 3.0 atomic charge")

    ref_uuid = _wan3_charge_uuid(ref_id)
    uid = int(resolve_billing_user_id(int(user_id)))
    ledger_id = str(uuid4())
    charge_reason = str(reason or WAN3_CHARGE_REASON).strip()
    if not charge_reason:
        raise ValueError("Wan 3.0 atomic charge requires a ledger reason")
    charge_meta = dict(meta or {})
    charge_meta.setdefault("wan3_recovery_open", True)
    charge_meta.setdefault("wan3_recovery_opened_at", _now_iso())

    try:
        response = supabase.rpc(
            WAN3_CHARGE_RPC,
            {
                "p_telegram_user_id": uid,
                "p_amount": amount,
                "p_reason": charge_reason,
                "p_ref_id": ref_uuid,
                "p_meta": charge_meta,
                "p_ledger_id": ledger_id,
            },
        ).execute()
    except Exception as exc:
        text = str(exc)
        match = re.search(r"WAN3_INSUFFICIENT_BALANCE\s*:\s*(\d+)\s*:\s*(\d+)", text)
        if match:
            raise Wan3InsufficientBalanceError(int(match.group(1)), int(match.group(2))) from exc
        if "nabex_wan3_charge_once" in text.lower() and ("not found" in text.lower() or "does not exist" in text.lower()):
            raise RuntimeError(
                "Wan 3.0 V5 atomic billing RPC is not installed. "
                "Apply sql/NABEX_WAN3_V5_ATOMIC_BILLING.sql before deploying V5."
            ) from exc
        raise

    data = _rpc_payload(getattr(response, "data", response))
    if not data or not bool(data.get("ok")):
        raise RuntimeError(f"Wan 3.0 atomic charge returned an invalid response: {data!r}")
    try:
        balance_after = int(data.get("balance_tokens") or 0)
    except Exception:
        balance_after = 0
    return {
        "ok": True,
        "charged": bool(data.get("charged")),
        "already_charged": bool(data.get("already_charged")),
        "ledger_id": str(data.get("ledger_id") or ""),
        "balance_tokens": balance_after,
        "telegram_user_id": int(data.get("telegram_user_id") or uid),
    }


def refund_wan3_once(user_id: int, tokens: int, *, reason: str, ref_id: str, meta: Optional[Dict[str, Any]] = None) -> bool:
    """Atomically refund a confirmed video debit and close its matching recovery row."""
    refund_reason = str(reason or WAN3_DEFAULT_REFUND_REASON).strip()
    charge_reason = REFUND_SOURCE_REASON_BY_REFUND_REASON.get(refund_reason)
    refunded = refund_seedance25_once(
        int(user_id), int(tokens), reason=refund_reason, ref_id=str(ref_id or ""), meta=dict(meta or {})
    )
    # refund_seedance25_once returns only after validating the exact positive
    # refund ledger row, including on an idempotent replay. Close the matching
    # source row regardless of whether this call created the credit or replayed it.
    if charge_reason:
        try:
            mark_wan3_refund_reconciled(
                str(ref_id or ""), stage="refund_rpc_confirmed", charge_reason=charge_reason
            )
        except Exception:
            pass
    return bool(refunded)


def _wan3_charge_row(ref_id: str, *, reason: str = WAN3_CHARGE_REASON) -> Optional[Dict[str, Any]]:
    ref = str(ref_id or "").strip()
    charge_reason = str(reason or WAN3_CHARGE_REASON).strip()
    if not ref or not charge_reason or supabase is None:
        return None
    response = (
        supabase.table("bot_balance_ledger")
        .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
        .eq("reason", charge_reason)
        .eq("ref_id", ref)
        .limit(1)
        .execute()
    )
    rows = list(getattr(response, "data", None) or [])
    return dict(rows[0]) if rows and isinstance(rows[0], dict) else None


def get_wan3_charge_meta(ref_id: str, *, charge_reason: str = WAN3_CHARGE_REASON) -> Optional[Dict[str, Any]]:
    """Read metadata from the exact source debit; never infer task state from Redis."""
    row = _wan3_charge_row(ref_id, reason=charge_reason)
    if not row:
        return None
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    return dict(meta)


def patch_wan3_charge_meta(
    ref_id: str, updates: Dict[str, Any], *, charge_reason: str = WAN3_CHARGE_REASON
) -> bool:
    """Merge recovery metadata without overwriting concurrent ledger updates.

    JSONB equality is used as a compare-and-swap guard. If another worker changes
    meta after our read, the UPDATE affects zero rows and we retry from fresh data.
    """
    ref = str(ref_id or "").strip()
    if not ref or supabase is None:
        return False
    patch = dict(updates or {})
    for _attempt in range(8):
        row = _wan3_charge_row(ref, reason=charge_reason)
        if not row:
            return False
        row_id = str(row.get("id") or "").strip()
        if not row_id:
            return False
        original_meta = row.get("meta")
        meta = dict(original_meta) if isinstance(original_meta, dict) else {}
        merged = dict(meta)
        merged.update(patch)
        merged["wan3_recovery_updated_at"] = _now_iso()

        query = supabase.table("bot_balance_ledger").update({"meta": merged}).eq("id", row_id)
        if original_meta is None:
            query = query.is_("meta", "null")
        else:
            # PostgREST expects JSON text for JSONB equality filters.
            # A Python dict may stringify with single quotes and be invalid JSON.
            query = query.filter("meta", "eq", json.dumps(original_meta, separators=(",", ":")))
        response = query.select("id").execute()
        if list(getattr(response, "data", None) or []):
            return True
    return False


def mark_wan3_refund_pending(
    ref_id: str,
    *,
    job_id: str,
    queue_name: str,
    tokens: int,
    refund_reason: str,
    stage: str,
    error: str = "",
    charge_reason: str = WAN3_CHARGE_REASON,
) -> bool:
    return patch_wan3_charge_meta(
        ref_id,
        {
            "wan3_recovery_open": True,
            "wan3_job_id": str(job_id or "").strip(),
            "wan3_queue_name": str(queue_name or "wan3").strip() or "wan3",
            "wan3_refund_pending": True,
            "wan3_refund_tokens": int(tokens or 0),
            "wan3_refund_reason": str(refund_reason or WAN3_DEFAULT_REFUND_REASON),
            "wan3_refund_stage": str(stage or "unknown")[:120],
            "wan3_refund_error": str(error or "")[:500],
            "wan3_refund_pending_at": _now_iso(),
        },
        charge_reason=charge_reason,
    )


def mark_wan3_refund_reconciled(
    ref_id: str, *, stage: str = "reconciler", charge_reason: str = WAN3_CHARGE_REASON
) -> bool:
    return patch_wan3_charge_meta(
        ref_id,
        {
            "wan3_recovery_open": False,
            "wan3_recovery_closed_at": _now_iso(),
            "wan3_recovery_closed_reason": str(stage or "reconciler")[:120],
            "wan3_refund_pending": False,
            "wan3_refund_reconciled": True,
            "wan3_refund_reconciled_at": _now_iso(),
            "wan3_refund_reconciled_stage": str(stage or "reconciler")[:120],
        },
        charge_reason=charge_reason,
    )


def wan3_refund_exists(ref_id: str, *, reason: str = WAN3_DEFAULT_REFUND_REASON) -> bool:
    ref = str(ref_id or "").strip()
    if not ref:
        return False
    return bool(ledger_ref_exists(reason=str(reason or WAN3_DEFAULT_REFUND_REASON), ref_id=ref))


def list_wan3_recovery_charges(*, batch_size: int = 250) -> List[Dict[str, Any]]:
    """Return *all* currently-open Wan/Kling recovery charges, in bounded pages.

    V4 scanned only the newest N charge rows, so an old unresolved charge could
    fall out of the window. V5 marks unresolved charge rows with
    ``meta.wan3_recovery_open=true`` and keyset-pages every such row by UUID.
    There is no global "last 500" cap. The query includes Wan 3.0, Kling 3.0 New, Kling Turbo, and Topaz Workspace source debit reasons.
    """
    if supabase is None:
        return []

    page_size = max(25, min(int(batch_size or 250), 1000))
    out: List[Dict[str, Any]] = []
    cursor_id = ""
    while True:
        query = (
            supabase.table("bot_balance_ledger")
            .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
            .in_("reason", [WAN3_CHARGE_REASON, "kling3_kie_create", "kling3_turbo_create", "workspace_topaz_photo"])
            .contains("meta", {"wan3_recovery_open": True})
            .order("id", desc=False)
            .limit(page_size)
        )
        if cursor_id:
            query = query.gt("id", cursor_id)
        response = query.execute()
        rows = [dict(row) for row in list(getattr(response, "data", None) or []) if isinstance(row, dict)]
        if not rows:
            break
        out.extend(rows)
        next_cursor = str(rows[-1].get("id") or "").strip()
        if not next_cursor or next_cursor == cursor_id:
            break
        cursor_id = next_cursor
        if len(rows) < page_size:
            break
    return out
