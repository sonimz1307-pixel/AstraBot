"""Atomic NABEX billing for HappyWan Video (standard tier).

Uses the existing audited charge/refund RPCs; no legacy balance-update fallback.
The SQL staging migration adds only the HappyWan charge reason to the existing
Wan/Seedance atomic charge function. Refunds use the existing generic RPC.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from billing_db import ledger_ref_exists, resolve_billing_user_id, supabase

HAPPYWAN_CHARGE_REASON = "happywan_video"
HAPPYWAN_REFUND_REASON = "happywan_video_refund"
HAPPYWAN_CHARGE_RPC = "nabex_wan3_charge_once"
HAPPYWAN_REFUND_RPC = "nabex_seedance25_refund_once"
HAPPYWAN_MODEL_IDS = {"happywan/video", "happywan/video-prime"}
HAPPYWAN_RESOLUTIONS = {"480P", "720P", "1080P"}
HAPPYWAN_ORIGINS = {"workspace_video", "telegram_video"}


class HappyWanBillingUnconfirmed(RuntimeError):
    """The financial result is unknown; generation/retry must remain blocked."""


class HappyWanBillingConflict(ValueError):
    """A stable request ID was reused with different settings or settlement."""


class HappyWanInsufficientBalance(RuntimeError):
    def __init__(self, balance: int, required: int):
        self.balance = max(0, int(balance or 0))
        self.required = max(0, int(required or 0))
        super().__init__(f"Insufficient balance: have {self.balance}, need {self.required}")


def _happywan_charge_ref(user_id: int, request_id: str, origin: str) -> str:
    request_uuid = uuid.UUID(str(request_id))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"nabex:happywan:{origin}:{user_id}:{request_uuid}"))


def prepare_happywan_charge(
    user_id: int,
    request_id: str,
    amount: int,
    payload: Dict[str, Any],
    *,
    origin: str,
) -> Dict[str, Any]:
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("Invalid HappyWan billing user")
    if type(amount) is not int or amount <= 0:
        raise ValueError("Positive integer HappyWan tariff required")
    if not isinstance(payload, dict):
        raise ValueError("HappyWan request payload must be an object")
    if origin not in HAPPYWAN_ORIGINS:
        raise ValueError("Invalid HappyWan billing origin")
    model = str(payload.get("model") or "").strip()
    resolution = str(payload.get("resolution") or "").strip().upper()
    if model not in HAPPYWAN_MODEL_IDS or resolution not in HAPPYWAN_RESOLUTIONS:
        raise ValueError("Invalid HappyWan model or resolution")
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return {
        "user_id": user_id,
        "ref_id": _happywan_charge_ref(user_id, request_id, origin),
        "amount": amount,
        "fingerprint": fingerprint,
        "model": model,
        "resolution": resolution,
        "origin": origin,
    }


def _rows(db, charge: Dict[str, Any], reason: str) -> List[Dict[str, Any]]:
    try:
        response = (
            db.table("bot_balance_ledger")
            .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
            .eq("telegram_user_id", charge["user_id"])
            .eq("reason", reason)
            .eq("ref_id", charge["ref_id"])
            .limit(2)
            .execute()
        )
    except Exception as exc:
        raise HappyWanBillingUnconfirmed("Unable to verify HappyWan ledger") from exc
    rows = getattr(response, "data", None)
    if not isinstance(rows, list) or len(rows) > 1:
        raise HappyWanBillingUnconfirmed("Unexpected HappyWan ledger result")
    return [dict(row) for row in rows if isinstance(row, dict)]


def _verified_charge(db, charge: Dict[str, Any], *, workspace_job_id: str = "") -> bool:
    rows = _rows(db, charge, HAPPYWAN_CHARGE_REASON)
    if not rows:
        return False
    row = rows[0]
    meta = row.get("meta")
    if (
        row.get("delta_tokens") != -charge["amount"]
        or not isinstance(meta, dict)
        or meta.get("request_fingerprint") != charge["fingerprint"]
        or meta.get("provider") != "kie"
        or meta.get("model") != charge["model"]
        or meta.get("resolution") != charge["resolution"]
        or meta.get("origin") != charge["origin"]
    ):
        raise HappyWanBillingConflict("HappyWan charge does not match the stable request")
    if workspace_job_id and meta.get("happywan_job_id") != workspace_job_id:
        raise HappyWanBillingConflict("HappyWan debit belongs to a different Workspace job")
    return True


def _verified_refund(db, charge: Dict[str, Any]) -> bool:
    rows = _rows(db, charge, HAPPYWAN_REFUND_REASON)
    if not rows:
        return False
    row = rows[0]
    meta = row.get("meta")
    if (
        row.get("delta_tokens") != charge["amount"]
        or not isinstance(meta, dict)
        or meta.get("request_fingerprint") != charge["fingerprint"]
        or meta.get("provider") != "kie"
        or meta.get("model") != charge["model"]
        or meta.get("resolution") != charge["resolution"]
        or meta.get("origin") != charge["origin"]
    ):
        raise HappyWanBillingConflict("HappyWan refund does not match the original charge")
    return True


def _rpc_payload(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list) and value:
        return _rpc_payload(value[0])
    return {}


def _rpc_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, list):
        return bool(value) and _rpc_bool(value[0])
    if isinstance(value, dict):
        for key in (HAPPYWAN_REFUND_RPC, "result", "ok", "refunded"):
            if key in value:
                return _rpc_bool(value[key])
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "t", "1", "yes"}:
            return True
        if lowered in {"false", "f", "0", "no"}:
            return False
    raise HappyWanBillingUnconfirmed("HappyWan refund RPC returned an invalid response")


def _charge_meta(charge: Dict[str, Any], meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    value = dict(meta or {})
    value.update({
        "provider": "kie",
        "model": charge["model"],
        "resolution": charge["resolution"],
        "origin": charge["origin"],
        "request_fingerprint": charge["fingerprint"],
    })
    return value


def _resolved_charge(charge: Dict[str, Any]) -> Dict[str, Any]:
    effective = dict(charge)
    effective["user_id"] = int(resolve_billing_user_id(int(charge["user_id"])))
    return effective


def charge_happywan_once(charge: Dict[str, Any], *, meta: Optional[Dict[str, Any]] = None) -> str:
    """Atomically debit tokens once and verify the committed ledger row."""
    db = supabase
    if db is None:
        raise HappyWanBillingUnconfirmed("Billing database unavailable")
    effective = _resolved_charge(charge)
    workspace_job_id = str((meta or {}).get("happywan_job_id") or "") if effective["origin"] == "workspace_video" else ""
    if _verified_refund(db, effective):
        raise HappyWanBillingConflict("This HappyWan request has already been refunded")
    if _verified_charge(db, effective, workspace_job_id=workspace_job_id):
        return charge["ref_id"]

    uid = effective["user_id"]
    charge_meta = _charge_meta(effective, meta)
    charge_meta.setdefault("happywan_recovery_open", True)
    try:
        response = db.rpc(HAPPYWAN_CHARGE_RPC, {
            "p_telegram_user_id": uid,
            "p_amount": int(charge["amount"]),
            "p_reason": HAPPYWAN_CHARGE_REASON,
            "p_ref_id": charge["ref_id"],
            "p_meta": charge_meta,
            "p_ledger_id": str(uuid.uuid5(uuid.UUID(charge["ref_id"]), "debit")),
        }).execute()
    except Exception as exc:
        message = str(exc)
        if _verified_charge(db, effective, workspace_job_id=workspace_job_id):
            if _verified_refund(db, effective):
                raise HappyWanBillingConflict("This HappyWan request has already been refunded") from exc
            return charge["ref_id"]
        match = re.search(r"HAPPYWAN_INSUFFICIENT_BALANCE\s*:\s*(\d+)\s*:\s*(\d+)", message, re.I)
        if match:
            raise HappyWanInsufficientBalance(int(match.group(1)), int(match.group(2))) from exc
        if HAPPYWAN_CHARGE_RPC in message.lower() and ("not found" in message.lower() or "does not exist" in message.lower()):
            raise HappyWanBillingUnconfirmed("HappyWan atomic charge migration is not installed") from exc
        raise HappyWanBillingUnconfirmed("HappyWan debit outcome is unknown; do not generate or retry") from exc

    result = _rpc_payload(getattr(response, "data", response))
    if not result.get("ok") or not _verified_charge(db, effective, workspace_job_id=workspace_job_id):
        raise HappyWanBillingUnconfirmed("HappyWan debit was not confirmed in the ledger")
    if _verified_refund(db, effective):
        raise HappyWanBillingConflict("This HappyWan request has already been refunded")
    return charge["ref_id"]


def refund_happywan_once(
    charge: Dict[str, Any],
    *,
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """Refund one verified HappyWan debit exactly once through the generic RPC."""
    db = supabase
    if db is None:
        raise HappyWanBillingUnconfirmed("Billing database unavailable")
    effective = _resolved_charge(charge)
    if not _verified_charge(db, effective):
        raise HappyWanBillingUnconfirmed("Original HappyWan debit is not confirmed")
    if _verified_refund(db, effective):
        return False

    uid = effective["user_id"]
    refund_meta = _charge_meta(effective, meta)
    ledger_id = str(uuid.uuid5(uuid.UUID(charge["ref_id"]), "refund"))
    try:
        response = db.rpc(HAPPYWAN_REFUND_RPC, {
            "p_telegram_user_id": uid,
            "p_amount": int(charge["amount"]),
            "p_reason": HAPPYWAN_REFUND_REASON,
            "p_ref_id": charge["ref_id"],
            "p_meta": refund_meta,
            "p_ledger_id": ledger_id,
        }).execute()
        result = _rpc_bool(getattr(response, "data", response))
    except Exception as exc:
        if _verified_refund(db, effective):
            return True
        raise HappyWanBillingUnconfirmed("HappyWan refund outcome unknown; keep settlement blocked") from exc

    if not _verified_refund(db, effective):
        raise HappyWanBillingUnconfirmed("HappyWan refund RPC did not produce a verified ledger row")
    return result


def get_happywan_charge_amount(user_id: int, *, ref_id: str) -> Optional[int]:
    db = supabase
    if db is None:
        raise HappyWanBillingUnconfirmed("Billing database unavailable")
    try:
        ref = str(uuid.UUID(str(ref_id)))
    except Exception as exc:
        raise ValueError("HappyWan charge ref must be UUID") from exc
    response = (
        db.table("bot_balance_ledger")
        .select("delta_tokens")
        .eq("telegram_user_id", int(resolve_billing_user_id(int(user_id))))
        .eq("reason", HAPPYWAN_CHARGE_REASON)
        .eq("ref_id", ref)
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None)
    if not isinstance(rows, list) or len(rows) > 1:
        raise HappyWanBillingUnconfirmed("Unexpected HappyWan charge lookup result")
    if not rows:
        return None
    delta = int(rows[0].get("delta_tokens"))
    if delta >= 0:
        raise HappyWanBillingUnconfirmed("HappyWan ledger row is not a debit")
    return abs(delta)


def get_happywan_workspace_charge_meta(user_id: int, request_id: str) -> Optional[Dict[str, Any]]:
    """Read the verified Workspace debit associated with a stable client request."""
    if supabase is None:
        raise HappyWanBillingUnconfirmed("Billing database unavailable")
    charge = _resolved_charge({
        "user_id": user_id,
        "ref_id": _happywan_charge_ref(user_id, request_id, "workspace_video"),
    })
    rows = _rows(supabase, charge, HAPPYWAN_CHARGE_REASON)
    if not rows:
        return None
    row = rows[0]
    meta = row.get("meta")
    delta = row.get("delta_tokens")
    if type(delta) is not int or delta >= 0 or not isinstance(meta, dict) or meta.get("origin") != "workspace_video":
        raise HappyWanBillingUnconfirmed("Unexpected HappyWan Workspace charge metadata")
    return meta


def get_happywan_workspace_charge_duration(user_id: int, request_id: str) -> Optional[int]:
    """Recover the requested duration for a Workspace row saved before it was stored separately."""
    meta = get_happywan_workspace_charge_meta(user_id, request_id)
    if meta is None:
        return None
    duration = meta.get("duration")
    if type(duration) is not int or (duration != -1 and not 2 <= duration <= 45):
        raise HappyWanBillingUnconfirmed("HappyWan requested duration is unknown")
    return duration


def patch_happywan_charge_meta(ref_id: str, updates: Dict[str, Any]) -> bool:
    db = supabase
    if db is None:
        return False
    ref = str(uuid.UUID(str(ref_id)))
    response = (
        db.table("bot_balance_ledger")
        .select("id,meta")
        .eq("reason", HAPPYWAN_CHARGE_REASON)
        .eq("ref_id", ref)
        .limit(2)
        .execute()
    )
    rows = getattr(response, "data", None) or []
    if len(rows) != 1 or not isinstance(rows[0], dict) or not rows[0].get("id"):
        return False
    old = rows[0].get("meta") if isinstance(rows[0].get("meta"), dict) else {}
    merged = dict(old)
    merged.update(dict(updates or {}))
    merged["happywan_recovery_updated_at"] = datetime.now(timezone.utc).isoformat()
    db.table("bot_balance_ledger").update({"meta": merged}).eq("id", rows[0]["id"]).execute()
    check = (
        db.table("bot_balance_ledger")
        .select("meta")
        .eq("reason", HAPPYWAN_CHARGE_REASON)
        .eq("ref_id", ref)
        .limit(1)
        .execute()
    )
    verified = getattr(check, "data", None) or []
    return bool(verified and isinstance(verified[0].get("meta"), dict)
                and all(verified[0]["meta"].get(k) == v for k, v in updates.items()))


def load_happywan_task_id(ref_id: str) -> str:
    db = supabase
    if db is None:
        return ""
    try:
        ref = str(uuid.UUID(str(ref_id)))
        response = (
            db.table("bot_balance_ledger")
            .select("meta")
            .eq("reason", HAPPYWAN_CHARGE_REASON)
            .eq("ref_id", ref)
            .limit(1)
            .execute()
        )
        rows = getattr(response, "data", None) or []
        meta = rows[0].get("meta") if rows and isinstance(rows[0].get("meta"), dict) else {}
        return str(meta.get("happywan_task_id") or "").strip()
    except Exception:
        return ""


def is_happywan_provider_submission_started(ref_id: str) -> bool:
    db = supabase
    if db is None:
        return True
    try:
        ref = str(uuid.UUID(str(ref_id)))
        response = (
            db.table("bot_balance_ledger")
            .select("meta")
            .eq("reason", HAPPYWAN_CHARGE_REASON)
            .eq("ref_id", ref)
            .limit(2)
            .execute()
        )
        rows = getattr(response, "data", None) or []
        if len(rows) != 1:
            return True
        meta = rows[0].get("meta") if isinstance(rows[0].get("meta"), dict) else {}
        return bool(meta.get("happywan_provider_submission_started") or meta.get("happywan_task_id"))
    except Exception:
        # Unknown marker state is treated as started: never risk a duplicate paid POST.
        return True


def mark_happywan_submission_started(ref_id: str, *, job_id: str) -> bool:
    """Persist the one-shot provider boundary before the first KIE POST.

    Returns True only for the process that first establishes the marker.
    A retry may recover a taskId from Redis/ledger, but must never recreate
    a missing provider task after this marker is present.
    """
    db = supabase
    if db is None:
        return False
    try:
        ref = str(uuid.UUID(str(ref_id)))
        response = (
            db.table("bot_balance_ledger")
            .select("id,meta")
            .eq("reason", HAPPYWAN_CHARGE_REASON)
            .eq("ref_id", ref)
            .limit(2)
            .execute()
        )
        rows = getattr(response, "data", None) or []
        if len(rows) != 1 or not isinstance(rows[0], dict) or not rows[0].get("id"):
            return False
        old = rows[0].get("meta") if isinstance(rows[0].get("meta"), dict) else {}
        if old.get("happywan_provider_submission_started") or old.get("happywan_task_id"):
            return False
        updates = {
            "happywan_provider_submission_started": True,
            "happywan_provider_submission_started_at": datetime.now(timezone.utc).isoformat(),
            "happywan_job_id": str(job_id or ""),
            "happywan_recovery_open": True,
        }
        merged = dict(old)
        merged.update(updates)
        db.table("bot_balance_ledger").update({"meta": merged}).eq("id", rows[0]["id"]).execute()
        check = (
            db.table("bot_balance_ledger")
            .select("meta")
            .eq("reason", HAPPYWAN_CHARGE_REASON)
            .eq("ref_id", ref)
            .limit(1)
            .execute()
        )
        verified = getattr(check, "data", None) or []
        meta = verified[0].get("meta") if verified and isinstance(verified[0].get("meta"), dict) else {}
        return bool(meta.get("happywan_provider_submission_started")
                    and not meta.get("happywan_task_id")
                    and meta.get("happywan_job_id") == str(job_id or ""))
    except Exception:
        return False


def persist_happywan_task_id(ref_id: str, task_id: str, job_id: str) -> bool:
    task = str(task_id or "").strip()
    if not task:
        return False
    return patch_happywan_charge_meta(ref_id, {
        "happywan_task_id": task,
        "happywan_job_id": str(job_id or ""),
        "happywan_provider_submission_started": True,
        "happywan_recovery_open": False,
        "happywan_recovery_closed_reason": "provider_task_id_saved",
        "happywan_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
    }) and load_happywan_task_id(ref_id) == task


def mark_happywan_refund_pending(
    ref_id: str,
    *,
    job_id: str,
    queue_name: str,
    tokens: int,
    stage: str,
    error: str = "",
) -> bool:
    return patch_happywan_charge_meta(ref_id, {
        "happywan_recovery_open": True,
        "happywan_job_id": str(job_id or ""),
        "happywan_queue_name": str(queue_name or "happywan"),
        "happywan_refund_pending": True,
        "happywan_refund_tokens": int(tokens or 0),
        "happywan_refund_reason": HAPPYWAN_REFUND_REASON,
        "happywan_refund_stage": str(stage or "unknown")[:120],
        "happywan_refund_error": str(error or "")[:500],
        "happywan_refund_pending_at": datetime.now(timezone.utc).isoformat(),
    })


def mark_happywan_refund_reconciled(ref_id: str, *, stage: str = "reconciler") -> bool:
    return patch_happywan_charge_meta(ref_id, {
        "happywan_recovery_open": False,
        "happywan_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
        "happywan_recovery_closed_reason": str(stage or "reconciler")[:120],
        "happywan_refund_pending": False,
        "happywan_refund_reconciled": True,
        "happywan_refund_reconciled_at": datetime.now(timezone.utc).isoformat(),
    })


def happywan_refund_exists(ref_id: str) -> bool:
    return bool(ledger_ref_exists(reason=HAPPYWAN_REFUND_REASON, ref_id=str(ref_id or "")))


def list_happywan_recovery_charges(*, batch_size: int = 250) -> List[Dict[str, Any]]:
    db = supabase
    if db is None:
        return []
    size = max(25, min(int(batch_size or 250), 1000))
    out: List[Dict[str, Any]] = []
    cursor = ""
    while True:
        query = (
            db.table("bot_balance_ledger")
            .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
            .eq("reason", HAPPYWAN_CHARGE_REASON)
            .contains("meta", {"happywan_recovery_open": True})
            .order("id", desc=False)
            .limit(size)
        )
        if cursor:
            query = query.gt("id", cursor)
        response = query.execute()
        rows = [dict(x) for x in (getattr(response, "data", None) or []) if isinstance(x, dict)]
        if not rows:
            break
        out.extend(rows)
        next_cursor = str(rows[-1].get("id") or "")
        if not next_cursor or next_cursor == cursor or len(rows) < size:
            break
        cursor = next_cursor
    return out
