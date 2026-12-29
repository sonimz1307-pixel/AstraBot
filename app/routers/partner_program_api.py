from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Literal

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.services.workspace_auth import get_current_workspace_user
from app.services.partner_program import (
    PartnerProgramError,
    admin_list_partners,
    admin_list_payouts,
    partner_rewards_mode,
    admin_payout_columns,
    admin_mark_payout_paid,
    admin_reject_payout,
    bind_referral,
    create_partner_payout,
    get_partner_dashboard,
    get_partner_payout_by_id,
    serialize_payout,
)
from queue_redis import enqueue_job
from app.services.admin_auth import require_admin_request, audit_admin_action

from billing_db import add_tokens, get_balance, ledger_ref_exists
from db_supabase import supabase
from subscriptions_db import (
    cancel_user_subscription,
    extend_user_subscription,
    get_current_subscription,
    list_subscription_plans,
    set_user_subscription,
)


class PartnerRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.endpoint.__name__ != "partner_create_payout":
            return handler

        async def payout_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Validation happens before the endpoint. Never echo input
                # values, raw JSON or request headers in a payout error.
                raise HTTPException(
                    status_code=422,
                    detail="Проверьте сумму, реквизиты и данные заявки.",
                ) from None

        return payout_handler


router = APIRouter(prefix="/api/partner", tags=["partner-program"], route_class=PartnerRoute)


class PartnerRefundReviewPayload(BaseModel):
    request_id: UUID
    decision: Literal["reviewed_no_adjustment", "escalate"]
    evidence_reference: str = Field(..., min_length=1, max_length=500)


@router.post("/admin/refund-reviews/{event_id}")
async def partner_record_refund_review(
    event_id: UUID,
    payload: PartnerRefundReviewPayload,
    x_tg_initdata: str = Header("", alias="X-TG-INITDATA"),
) -> Dict[str, Any]:
    # Keep the candidate endpoint unavailable until its schema and access are reviewed.
    if os.getenv("PARTNER_MANUAL_REVIEW_ENABLED", "") != "1":
        raise HTTPException(status_code=404, detail="Not found")
    from app.routers.prompts_admin import _check_telegram_init_data, ADMIN_IDS
    from app.services.partner_manual_review import reviewer_identity, record_review
    import asyncio

    verified = _check_telegram_init_data(x_tg_initdata)
    try:
        reviewer = reviewer_identity(verified, ADMIN_IDS, int(datetime.now(timezone.utc).timestamp()))
    except ValueError:
        raise HTTPException(status_code=403, detail="Reviewer identity required") from None
    try:
        receipt = await asyncio.to_thread(
            record_review, supabase, request_id=payload.request_id, event_id=event_id,
            reviewer_id=reviewer, decision=payload.decision,
            evidence_reference=payload.evidence_reference,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid review") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Review receipt not confirmed") from None
    return {"ok": True, "request_id": receipt}

PARTNER_EVENTS_QUEUE_NAME = (os.getenv("PARTNER_EVENTS_QUEUE_NAME", "partner_events") or "partner_events").strip() or "partner_events"


class ReferralBindPayload(BaseModel):
    ref_code: str = Field(..., min_length=3, max_length=64)
    source: str = Field("site", max_length=40)


class PayoutCreatePayload(BaseModel):
    amount_rub: float = Field(..., gt=0)
    card_number: str = Field(..., min_length=12, max_length=32)
    card_holder_name: str = Field(..., min_length=5, max_length=160)
    comment: Optional[str] = Field(None, max_length=500)
    # Client-generated request key. When present, the DB guarantees that retries
    # of the same payout request return the original payout instead of creating
    # a second one. Kept optional for compatibility with older cached clients.
    idempotency_key: Optional[str] = Field(None, min_length=16, max_length=128)


class AdminPayoutActionPayload(BaseModel):
    admin_user_id: Optional[int] = None
    admin_note: Optional[str] = Field(None, max_length=500)


def _uid_from_user(user: Dict[str, Any]) -> int:
    uid = int(user.get("workspace_user_id") or user.get("telegram_user_id") or user.get("id") or 0)
    if uid <= 0:
        raise HTTPException(status_code=401, detail="Не удалось определить пользователя.")
    return uid


def _require_admin(request: Request, x_admin_token: Optional[str]) -> None:
    require_admin_request(request, x_admin_token)


async def _notify_payout_created(payout: Optional[Dict[str, Any]]) -> None:
    if not payout:
        return
    try:
        await enqueue_job(
            {
                "job_id": f"partner_payout_notify_{uuid4().hex}",
                "kind": "partner_payout_created",
                "payout": payout,
            },
            queue_name=PARTNER_EVENTS_QUEUE_NAME,
        )
    except Exception:
        # Notification must not break the payout request.
        pass


async def _notify_payout_status_changed(payout: Optional[Dict[str, Any]]) -> None:
    if not payout:
        return
    try:
        await enqueue_job(
            {
                "job_id": f"partner_payout_status_{uuid4().hex}",
                "kind": "partner_payout_status",
                "payout": {k: payout.get(k) for k in ("id", "partner_user_id", "amount_rub", "status")},
            },
            queue_name=PARTNER_EVENTS_QUEUE_NAME,
        )
    except Exception:
        # Status notification is best-effort and must never break admin action.
        pass


@router.get("/me")
async def partner_me(user: Dict[str, Any] = Depends(get_current_workspace_user)) -> Dict[str, Any]:
    try:
        return get_partner_dashboard(_uid_from_user(user))
    except HTTPException:
        raise
    except PartnerProgramError:
        raise HTTPException(status_code=400, detail="Партнёрский кабинет недоступен.") from None
    except Exception:
        raise HTTPException(status_code=500, detail="Не удалось загрузить партнёрский кабинет.") from None


@router.post("/referral/bind")
async def partner_bind_referral(payload: ReferralBindPayload, user: Dict[str, Any] = Depends(get_current_workspace_user)) -> Dict[str, Any]:
    try:
        return bind_referral(
            referred_user_id=_uid_from_user(user),
            ref_code=payload.ref_code,
            source=payload.source or "site",
            meta={"origin": "workspace_api"},
        )
    except PartnerProgramError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Referral bind error: {e}")


@router.post("/payouts")
async def partner_create_payout(
    payload: PayoutCreatePayload,
    background_tasks: BackgroundTasks,
    user: Dict[str, Any] = Depends(get_current_workspace_user),
) -> Dict[str, Any]:
    uid = _uid_from_user(user)
    try:
        out = create_partner_payout(
            partner_user_id=uid,
            amount_rub=payload.amount_rub,
            card_number=payload.card_number,
            card_holder_name=payload.card_holder_name,
            comment=payload.comment or "",
            idempotency_key=payload.idempotency_key or "",
        )
        # The payout itself is already committed in Supabase at this point.
        # Admin notification is best-effort and must never delay the client response.
        # An idempotent replay returns the existing payout and must not notify twice.
        if out.get("created", True):
            background_tasks.add_task(_notify_payout_created, out.get("payout"))
        payout = out.get("payout") or {}
        return {
            **{k: out.get(k) for k in ("ok", "payout_id", "created", "idempotent_replay")},
            "payout": {k: payout.get(k) for k in ("id", "amount_rub", "status", "card_last4")},
        }
    except PartnerProgramError:
        raise HTTPException(status_code=400, detail="Проверьте условия вывода или обратитесь в поддержку.") from None
    except Exception as e:
        message = str(e)
        if "min_payout" in message:
            raise HTTPException(status_code=400, detail="Минимальная сумма вывода — 1000 ₽.")
        if "insufficient_partner_balance" in message:
            raise HTTPException(status_code=400, detail="Недостаточно средств для вывода.")
        if "bad_card" in message:
            raise HTTPException(status_code=400, detail="Проверь номер карты и ФИО.")
        raise HTTPException(status_code=500, detail="Статус заявки не подтверждён. Проверьте историю выплат.") from None


@router.get("/admin/payouts")
async def partner_admin_payouts(
    request: Request,
    status: str = Query("pending", max_length=40),
    limit: int = Query(100, ge=1, le=300),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    try:
        return admin_list_payouts(status=status, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Admin payouts error: {e}")


@router.post("/admin/payouts/{payout_id}/paid")
async def partner_admin_payout_paid(
    request: Request,
    payout_id: str,
    payload: AdminPayoutActionPayload,
    background_tasks: BackgroundTasks,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    try:
        out = admin_mark_payout_paid(
            payout_id=payout_id,
            admin_user_id=payload.admin_user_id,
            admin_note=payload.admin_note or "",
        )
        try:
            payout = get_partner_payout_by_id(payout_id)
        except Exception:
            payout = None
        if payout:
            background_tasks.add_task(_notify_payout_status_changed, payout)
        return out
    except PartnerProgramError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Mark payout paid error: {e}")


@router.post("/admin/payouts/{payout_id}/reject")
async def partner_admin_payout_reject(
    request: Request,
    payout_id: str,
    payload: AdminPayoutActionPayload,
    background_tasks: BackgroundTasks,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    try:
        out = admin_reject_payout(
            payout_id=payout_id,
            admin_user_id=payload.admin_user_id,
            admin_note=payload.admin_note or "",
        )
        try:
            payout = get_partner_payout_by_id(payout_id)
        except Exception:
            payout = None
        if payout:
            background_tasks.add_task(_notify_payout_status_changed, payout)
        return out
    except PartnerProgramError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reject payout error: {e}")


@router.get("/admin/partners")
async def partner_admin_partners(
    request: Request,
    limit: int = Query(100, ge=1, le=300),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    try:
        return admin_list_partners(limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Admin partners error: {e}")

# ==========================================================
# Nabex Admin Console MVP
# - search users
# - balance and token ledger
# - manual token +/- with ledger
# - generation history and admin fail/refund actions
# - partner payouts remain handled by existing endpoints above
# ==========================================================

_ADMIN_GENERATION_TABLES: Dict[str, str] = {
    "video": "workspace_video_generations",
    "image": "workspace_image_generations",
    "music": "workspace_music_generations",
    "voice": "workspace_voice_generations",
}

_PAYMENT_REASON_RE = re.compile(r"(topup|payment|yookassa|stars|плат|pay)", re.I)


class AdminTokenAdjustPayload(BaseModel):
    delta_tokens: int = Field(..., description="Positive to add, negative to subtract")
    reason: Optional[str] = Field(None, max_length=120)
    comment: Optional[str] = Field(None, max_length=1000)
    ref_id: Optional[str] = Field(None, max_length=120)


class AdminGenerationFailPayload(BaseModel):
    refund_tokens: int = Field(0, ge=0, le=100000)
    admin_note: Optional[str] = Field(None, max_length=1000)


class AdminSubscriptionSetPayload(BaseModel):
    plan_code: str = Field(..., max_length=40)
    duration_days: int = Field(30, ge=1, le=3660)
    admin_id: Optional[str] = Field(None, max_length=120)
    comment: Optional[str] = Field(None, max_length=1000)


class AdminSubscriptionExtendPayload(BaseModel):
    days: int = Field(30, ge=1, le=3660)
    admin_id: Optional[str] = Field(None, max_length=120)
    comment: Optional[str] = Field(None, max_length=1000)


class AdminSubscriptionCancelPayload(BaseModel):
    admin_id: Optional[str] = Field(None, max_length=120)
    comment: Optional[str] = Field(None, max_length=1000)


def _admin_sb():
    if supabase is None:
        raise RuntimeError("Supabase disabled: SUPABASE_URL / SUPABASE_SERVICE_KEY not set")
    return supabase


def _admin_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _safe_str(value: Any, limit: int = 500) -> str:
    return str(value or "").strip()[:limit]


def _try_rows(table: str, select: str = "*", limit: int = 50, **filters: Any) -> List[Dict[str, Any]]:
    sb = _admin_sb()
    try:
        q = sb.table(table).select(select)
        for key, value in filters.items():
            q = q.eq(key, value)
        res = q.limit(max(1, min(int(limit or 50), 500))).execute()
        return list(getattr(res, "data", None) or [])
    except Exception:
        return []


def _try_one(table: str, select: str = "*", **filters: Any) -> Optional[Dict[str, Any]]:
    rows = _try_rows(table, select=select, limit=1, **filters)
    return rows[0] if rows else None


def _try_ordered_rows(
    table: str,
    *,
    select: str = "*",
    order: str = "created_at",
    desc: bool = True,
    limit: int = 50,
    **filters: Any,
) -> List[Dict[str, Any]]:
    sb = _admin_sb()
    try:
        q = sb.table(table).select(select)
        for key, value in filters.items():
            q = q.eq(key, value)
        res = q.order(order, desc=desc).limit(max(1, min(int(limit or 50), 500))).execute()
        return list(getattr(res, "data", None) or [])
    except Exception:
        try:
            q = sb.table(table).select(select)
            for key, value in filters.items():
                q = q.eq(key, value)
            res = q.limit(max(1, min(int(limit or 50), 500))).execute()
            rows = list(getattr(res, "data", None) or [])
            rows.sort(key=lambda r: str((r or {}).get(order) or ""), reverse=bool(desc))
            return rows
        except Exception:
            return []


def _admin_log_action(
    *,
    action: str,
    target_user_id: Optional[int] = None,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    before: Optional[Dict[str, Any]] = None,
    after: Optional[Dict[str, Any]] = None,
) -> None:
    # Optional table. If it does not exist, admin API must still work.
    try:
        _admin_sb().table("admin_actions_log").insert(
            {
                "action": _safe_str(action, 120),
                "target_user_id": int(target_user_id) if target_user_id else None,
                "target_type": _safe_str(target_type, 80) or None,
                "target_id": _safe_str(target_id, 160) or None,
                "payload": payload or {},
                "before_json": before or {},
                "after_json": after or {},
                "created_at": _admin_now_iso(),
            }
        ).execute()
    except Exception:
        pass


def _workspace_account_public(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {
        "id": _safe_int(row.get("id")),
        "email": row.get("email"),
        "email_verified": bool(row.get("email_verified", False)),
        "telegram_user_id": row.get("telegram_user_id"),
        "username": row.get("username"),
        "first_name": row.get("first_name"),
        "last_name": row.get("last_name"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "last_login_at": row.get("last_login_at"),
    }


def _bot_user_public(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {
        "telegram_user_id": row.get("telegram_user_id"),
        "username": row.get("username"),
        "first_name": row.get("first_name"),
        "last_name": row.get("last_name"),
        "language_code": row.get("language_code"),
        "is_premium": row.get("is_premium"),
        "last_seen_at": row.get("last_seen_at"),
        "updated_at": row.get("updated_at"),
    }


def _resolve_admin_user_ids(user_id: int) -> Dict[str, Any]:
    uid = int(user_id)
    account = _try_one(
        "workspace_accounts",
        "id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at",
        id=uid,
    )
    if not account:
        account = _try_one(
            "workspace_accounts",
            "id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at",
            telegram_user_id=uid,
        )
    effective_id = int((account or {}).get("id") or uid)
    linked_tg = (account or {}).get("telegram_user_id")
    ids = [effective_id]
    if linked_tg not in (None, ""):
        try:
            tg_int = int(linked_tg)
            if tg_int not in ids:
                ids.append(tg_int)
        except Exception:
            pass
    if uid not in ids:
        ids.append(uid)
    return {"effective_user_id": effective_id, "linked_ids": ids, "account": account}


def _balance_row(user_id: int) -> Dict[str, Any]:
    row = _try_one("bot_user_balance", "telegram_user_id,balance_tokens,updated_at", telegram_user_id=int(user_id)) or {}
    if not row:
        try:
            return {"telegram_user_id": int(user_id), "balance_tokens": int(get_balance(int(user_id)) or 0), "updated_at": None}
        except Exception:
            return {"telegram_user_id": int(user_id), "balance_tokens": 0, "updated_at": None}
    return row


def _ledger_rows_for_ids(user_ids: List[int], *, limit: int) -> List[Dict[str, Any]]:
    all_rows: List[Dict[str, Any]] = []
    for uid in user_ids:
        rows = _try_ordered_rows(
            "bot_balance_ledger",
            select="id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at",
            order="created_at",
            desc=True,
            limit=limit,
            telegram_user_id=int(uid),
        )
        for row in rows:
            row["ledger_user_id"] = int(uid)
            all_rows.append(row)
    all_rows.sort(key=lambda r: str((r or {}).get("created_at") or ""), reverse=True)
    return all_rows[: max(1, min(int(limit or 50), 200))]


def _serialize_ledger(rows: List[Dict[str, Any]], *, current_balance: int) -> List[Dict[str, Any]]:
    # Estimate visible running balance for the primary/effective balance only.
    running_after = int(current_balance or 0)
    out: List[Dict[str, Any]] = []
    for row in rows:
        delta = _safe_int(row.get("delta_tokens"))
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        item = {
            "id": row.get("id"),
            "ledger_user_id": row.get("ledger_user_id") or row.get("telegram_user_id"),
            "telegram_user_id": row.get("telegram_user_id"),
            "delta_tokens": delta,
            "reason": row.get("reason"),
            "ref_id": row.get("ref_id"),
            "meta": meta,
            "created_at": row.get("created_at"),
            "balance_after_estimated": running_after,
            "balance_before_estimated": running_after - delta,
        }
        running_after -= delta
        out.append(item)
    return out


def _payment_like_rows(ledger_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for row in ledger_items:
        reason = str(row.get("reason") or "")
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        if int(row.get("delta_tokens") or 0) > 0 and (_PAYMENT_REASON_RE.search(reason) or meta.get("payment_id") or meta.get("charge_id")):
            items.append(row)
    return items[:50]


def _generation_rows_for_user(user_id: int, *, limit: int = 20) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for kind, table in _ADMIN_GENERATION_TABLES.items():
        rows = _try_ordered_rows(table, select="*", order="created_at", desc=True, limit=limit, user_id=str(user_id))
        # Some schemas store user_id as bigint; PostgREST usually casts, but fallback just in case.
        if not rows:
            rows = _try_ordered_rows(table, select="*", order="created_at", desc=True, limit=limit, user_id=int(user_id))
        for row in rows:
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            output_url = (
                row.get("provider_video_url")
                or row.get("video_url")
                or row.get("audio_url")
                or row.get("download_url")
                or row.get("public_url")
                or row.get("output_url")
                or row.get("image_url")
            )
            if not output_url and isinstance(row.get("image_urls_json"), list) and row.get("image_urls_json"):
                output_url = row.get("image_urls_json")[0]
            items.append(
                {
                    "kind": kind,
                    "table": table,
                    "id": row.get("id"),
                    "user_id": row.get("user_id"),
                    "provider": row.get("provider"),
                    "model": row.get("model"),
                    "mode": row.get("mode"),
                    "status": row.get("status"),
                    "task_id": row.get("task_id") or row.get("provider_task_id"),
                    "prompt": row.get("prompt") or row.get("text") or row.get("title") or row.get("idea_text"),
                    "cost_tokens": row.get("tokens_cost") or row.get("cost_tokens") or meta.get("tokens_cost") or meta.get("cost_tokens"),
                    "output_url": output_url,
                    "error_code": row.get("error_code"),
                    "error_message": row.get("error_message"),
                    "created_at": row.get("created_at"),
                    "updated_at": row.get("updated_at"),
                    "completed_at": row.get("completed_at"),
                }
            )
    items.sort(key=lambda r: str((r or {}).get("created_at") or ""), reverse=True)
    return items[: max(1, min(int(limit or 20), 100))]


def _partner_info_for_user(user_id: int) -> Dict[str, Any]:
    profile = _try_one("partner_profiles", "user_id,ref_code,status,created_at,updated_at", user_id=int(user_id))
    balance = _try_one(
        "partner_balances",
        "partner_user_id,earned_total_rub,available_balance_rub,pending_payout_balance_rub,paid_total_rub,updated_at",
        partner_user_id=int(user_id),
    )
    referred_by = _try_one("partner_referrals", "id,partner_user_id,ref_code,source,first_paid_at,created_at", referred_user_id=int(user_id))
    return {"profile": profile, "balance": balance, "referred_by": referred_by}


def _user_search_candidate(*, user_id: int, source: str, account: Optional[Dict[str, Any]] = None, bot_user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    resolved = _resolve_admin_user_ids(int(user_id))
    account = account or resolved.get("account")
    effective_id = int(resolved.get("effective_user_id") or user_id)
    linked_tg = (account or {}).get("telegram_user_id")
    if not bot_user and linked_tg not in (None, ""):
        bot_user = _try_one("bot_users", "telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at", telegram_user_id=int(linked_tg))
    if not bot_user:
        bot_user = _try_one("bot_users", "telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at", telegram_user_id=int(user_id))
    bal = _balance_row(effective_id)
    partner = _partner_info_for_user(effective_id)
    return {
        "source": source,
        "user_id": effective_id,
        "input_user_id": int(user_id),
        "linked_ids": resolved.get("linked_ids") or [effective_id],
        "workspace_account": _workspace_account_public(account),
        "bot_user": _bot_user_public(bot_user),
        "balance_tokens": _safe_int(bal.get("balance_tokens")),
        "partner_ref_code": (partner.get("profile") or {}).get("ref_code"),
        "is_partner": bool(partner.get("profile")),
    }


def _dedupe_candidates(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out = []
    for item in items:
        key = int(item.get("user_id") or 0)
        if key <= 0 or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:50]


@router.get("/admin/users/search")
async def partner_admin_user_search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=120),
    limit: int = Query(20, ge=1, le=50),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    query = str(q or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Введите поисковый запрос.")
    candidates: List[Dict[str, Any]] = []
    numeric = int(query) if query.isdigit() else None

    if numeric:
        account = _try_one("workspace_accounts", "id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at", id=numeric)
        if account:
            candidates.append(_user_search_candidate(user_id=int(account["id"]), source="workspace_accounts.id", account=account))
        account_by_tg = _try_one("workspace_accounts", "id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at", telegram_user_id=numeric)
        if account_by_tg:
            candidates.append(_user_search_candidate(user_id=int(account_by_tg["id"]), source="workspace_accounts.telegram_user_id", account=account_by_tg))
        bot_user = _try_one("bot_users", "telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at", telegram_user_id=numeric)
        if bot_user:
            candidates.append(_user_search_candidate(user_id=numeric, source="bot_users.telegram_user_id", bot_user=bot_user))
        bal = _try_one("bot_user_balance", "telegram_user_id,balance_tokens,updated_at", telegram_user_id=numeric)
        if bal:
            candidates.append(_user_search_candidate(user_id=numeric, source="bot_user_balance.telegram_user_id"))

    # email / username search in workspace accounts.
    if "@" in query:
        for row in _try_rows("workspace_accounts", "id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at", limit=limit, email=query.lower()):
            candidates.append(_user_search_candidate(user_id=int(row["id"]), source="workspace_accounts.email", account=row))
        try:
            res = _admin_sb().table("workspace_accounts").select("id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at").ilike("email", f"%{query.lower()}%").limit(limit).execute()
            for row in (getattr(res, "data", None) or []):
                candidates.append(_user_search_candidate(user_id=int(row["id"]), source="workspace_accounts.email_like", account=row))
        except Exception:
            pass
    else:
        like = f"%{query.lstrip('@')}%"
        try:
            res = _admin_sb().table("workspace_accounts").select("id,email,email_verified,telegram_user_id,username,first_name,last_name,created_at,updated_at,last_login_at").ilike("username", like).limit(limit).execute()
            for row in (getattr(res, "data", None) or []):
                candidates.append(_user_search_candidate(user_id=int(row["id"]), source="workspace_accounts.username", account=row))
        except Exception:
            pass
        try:
            res = _admin_sb().table("bot_users").select("telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at").ilike("username", like).limit(limit).execute()
            for row in (getattr(res, "data", None) or []):
                candidates.append(_user_search_candidate(user_id=int(row["telegram_user_id"]), source="bot_users.username", bot_user=row))
        except Exception:
            pass

    # Partner ref-code search.
    try:
        res = _admin_sb().table("partner_profiles").select("user_id,ref_code,status,created_at,updated_at").ilike("ref_code", f"%{query.upper()}%").limit(limit).execute()
        for row in (getattr(res, "data", None) or []):
            candidates.append(_user_search_candidate(user_id=int(row["user_id"]), source="partner_profiles.ref_code"))
    except Exception:
        pass

    return {"ok": True, "items": _dedupe_candidates(candidates)}



@router.get("/admin/users/{user_id}/commission-report", include_in_schema=False)
def partner_commission_report(
    request: Request,
    user_id: int,
    page: int = Query(1, ge=1, le=1000000),
    x_admin_token: Optional[str] = Header(None),
):
    from fastapi.responses import HTMLResponse
    from app.services.partner_statement import read_page, render

    _require_admin(request, x_admin_token)
    if user_id <= 0:
        raise HTTPException(400, "Invalid partner ID")
    headers = {
        "Cache-Control": "private, no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        "Referrer-Policy": "no-referrer",
    }
    try:
        rows, total = read_page(_admin_sb(), user_id, page)
    except Exception:
        return HTMLResponse("Не удалось прочитать комиссии. Данные не проверены.",
                            status_code=503, headers=headers)
    return HTMLResponse(render(user_id, rows, total, page), headers=headers)

@router.get("/admin/users/{user_id}/overview")
async def partner_admin_user_overview(
    request: Request,
    user_id: int,
    ledger_limit: int = Query(80, ge=1, le=200),
    generation_limit: int = Query(40, ge=1, le=100),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    linked_ids = [int(x) for x in (resolved.get("linked_ids") or [effective_id])]
    account = resolved.get("account")
    linked_tg = (account or {}).get("telegram_user_id")
    bot_user = None
    if linked_tg not in (None, ""):
        bot_user = _try_one("bot_users", "telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at", telegram_user_id=int(linked_tg))
    if not bot_user:
        bot_user = _try_one("bot_users", "telegram_user_id,username,first_name,last_name,language_code,is_premium,last_seen_at,updated_at", telegram_user_id=int(user_id))
    balance = _balance_row(effective_id)
    old_balances = [_balance_row(uid) for uid in linked_ids if uid != effective_id]
    ledger_rows = _ledger_rows_for_ids(linked_ids, limit=ledger_limit)
    ledger_items = _serialize_ledger(ledger_rows, current_balance=_safe_int(balance.get("balance_tokens")))
    generations: List[Dict[str, Any]] = []
    seen_generations = set()
    for gen_uid in linked_ids:
        for gen_item in _generation_rows_for_user(int(gen_uid), limit=generation_limit):
            gen_key = (str(gen_item.get("table") or ""), str(gen_item.get("id") or ""))
            if gen_key in seen_generations:
                continue
            seen_generations.add(gen_key)
            generations.append(gen_item)
    generations.sort(key=lambda r: str((r or {}).get("created_at") or ""), reverse=True)
    generations = generations[: max(1, min(int(generation_limit or 40), 100))]
    partner = _partner_info_for_user(effective_id)
    reward_mode = partner_rewards_mode()
    payouts = _try_ordered_rows("partner_payouts", select=admin_payout_columns(reward_mode), order="created_at", desc=True, limit=30, partner_user_id=effective_id)
    commissions = _try_ordered_rows("partner_commissions", select="*", order="created_at", desc=True, limit=30, partner_user_id=effective_id)
    try:
        subscription = get_current_subscription(effective_id)
    except Exception as exc:
        subscription = {"plan_code": "free", "status": "free", "is_active": False, "error": str(exc)}

    return {
        "ok": True,
        "user": {
            "user_id": effective_id,
            "input_user_id": int(user_id),
            "linked_ids": linked_ids,
            "workspace_account": _workspace_account_public(account),
            "bot_user": _bot_user_public(bot_user),
        },
        "balance": {
            "primary": balance,
            "old_or_linked_balances": old_balances,
        },
        "subscription": subscription,
        "ledger": ledger_items,
        "payments": _payment_like_rows(ledger_items),
        "generations": generations,
        "partner": partner,
        "partner_rewards_mode": reward_mode,
        "partner_payouts_read_only": reward_mode != "rub",
        "partner_payouts": [serialize_payout(row, include_sensitive=reward_mode == "rub") for row in payouts],
        "partner_commissions": commissions,
    }


@router.get("/admin/subscription-plans")
async def partner_admin_subscription_plans(
    request: Request,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    try:
        # Plans are seeded only by SQL migration. This GET endpoint must not mutate tariff rows.
        return {"ok": True, "items": list_subscription_plans(include_inactive=True)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Subscription plans error: {e}")


@router.get("/admin/users/{user_id}/subscription")
async def partner_admin_user_subscription(
    request: Request,
    user_id: int,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    return {"ok": True, "user_id": effective_id, "subscription": get_current_subscription(effective_id)}


@router.post("/admin/users/{user_id}/subscription/set")
async def partner_admin_set_user_subscription(
    request: Request,
    user_id: int,
    payload: AdminSubscriptionSetPayload,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    try:
        before = get_current_subscription(effective_id)
        out = set_user_subscription(
            effective_id,
            payload.plan_code,
            duration_days=int(payload.duration_days or 30),
            source="admin",
            admin_id=payload.admin_id or None,
            comment=payload.comment or "",
            meta={"origin": "nabex_admin_panel", "input_user_id": int(user_id)},
        )
        _admin_log_action(
            action="subscription_set",
            target_user_id=effective_id,
            target_type="user",
            target_id=str(effective_id),
            payload={"plan_code": payload.plan_code, "duration_days": payload.duration_days, "comment": payload.comment},
            before=before,
            after=out.get("current") or {},
        )
        return out
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось поставить тариф: {e}")


@router.post("/admin/users/{user_id}/subscription/extend")
async def partner_admin_extend_user_subscription(
    request: Request,
    user_id: int,
    payload: AdminSubscriptionExtendPayload,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    try:
        out = extend_user_subscription(
            effective_id,
            days=int(payload.days or 30),
            source="admin",
            admin_id=payload.admin_id or None,
            comment=payload.comment or "",
        )
        _admin_log_action(
            action="subscription_extend",
            target_user_id=effective_id,
            target_type="user",
            target_id=str(effective_id),
            payload={"days": payload.days, "comment": payload.comment},
            before=out.get("before") or {},
            after=out.get("current") or {},
        )
        return out
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось продлить тариф: {e}")


@router.post("/admin/users/{user_id}/subscription/cancel")
async def partner_admin_cancel_user_subscription(
    request: Request,
    user_id: int,
    payload: AdminSubscriptionCancelPayload,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    try:
        out = cancel_user_subscription(
            effective_id,
            source="admin",
            admin_id=payload.admin_id or None,
            comment=payload.comment or "",
        )
        _admin_log_action(
            action="subscription_cancel",
            target_user_id=effective_id,
            target_type="user",
            target_id=str(effective_id),
            payload={"comment": payload.comment},
            before=out.get("before") or {},
            after=out.get("current") or {},
        )
        return out
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось отменить тариф: {e}")


@router.post("/admin/users/{user_id}/tokens/adjust")
async def partner_admin_adjust_tokens(
    request: Request,
    user_id: int,
    payload: AdminTokenAdjustPayload,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    resolved = _resolve_admin_user_ids(int(user_id))
    effective_id = int(resolved.get("effective_user_id") or user_id)
    delta = int(payload.delta_tokens)
    if delta == 0:
        raise HTTPException(status_code=400, detail="delta_tokens cannot be 0")
    before_balance = _safe_int(_balance_row(effective_id).get("balance_tokens"))
    reason_text = _safe_str(payload.reason or ("admin_manual_add" if delta > 0 else "admin_manual_subtract"), 80)
    if not reason_text.startswith("admin_"):
        reason_text = f"admin_{reason_text}"[:80]
    meta = {
        "origin": "nabex_admin_panel",
        "comment": _safe_str(payload.comment, 1000),
        "input_user_id": int(user_id),
        "effective_user_id": effective_id,
    }
    try:
        ledger_id = add_tokens(
            effective_id,
            delta,
            reason=reason_text,
            ref_id=_safe_str(payload.ref_id, 120) or None,
            meta=meta,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Не удалось изменить баланс: {e}")
    after_balance = _safe_int(_balance_row(effective_id).get("balance_tokens"))
    _admin_log_action(
        action="tokens_adjust",
        target_user_id=effective_id,
        target_type="user",
        target_id=str(effective_id),
        payload={"delta_tokens": delta, "reason": reason_text, "comment": payload.comment, "ref_id": payload.ref_id},
        before={"balance_tokens": before_balance},
        after={"balance_tokens": after_balance, "ledger_id": ledger_id},
    )
    return {
        "ok": True,
        "user_id": effective_id,
        "delta_tokens": delta,
        "before_balance": before_balance,
        "after_balance": after_balance,
        "ledger_id": ledger_id,
    }


@router.post("/admin/generations/{kind}/{generation_id}/mark-failed")
async def partner_admin_generation_mark_failed(
    request: Request,
    kind: str,
    generation_id: str,
    payload: AdminGenerationFailPayload,
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    kind_key = str(kind or "").strip().lower()
    table = _ADMIN_GENERATION_TABLES.get(kind_key)
    if not table:
        raise HTTPException(status_code=400, detail="Unknown generation kind")
    gen_id = _safe_str(generation_id, 120)
    if not gen_id:
        raise HTTPException(status_code=400, detail="generation_id is required")
    before = _try_one(table, "*", id=gen_id)
    if not before:
        raise HTTPException(status_code=404, detail="Generation not found")
    user_id = _safe_int(before.get("user_id"))
    note = _safe_str(payload.admin_note or "Сброшено админом", 1000)
    patch_full = {
        "status": "failed",
        "error_code": "admin_mark_failed",
        "error_message": note,
        "updated_at": _admin_now_iso(),
        "completed_at": _admin_now_iso(),
    }
    try:
        _admin_sb().table(table).update(patch_full).eq("id", gen_id).execute()
    except Exception:
        try:
            _admin_sb().table(table).update({"status": "failed", "error_message": note, "updated_at": _admin_now_iso()}).eq("id", gen_id).execute()
        except Exception:
            _admin_sb().table(table).update({"status": "failed"}).eq("id", gen_id).execute()
    after = _try_one(table, "*", id=gen_id) or {}
    refund_ledger_id = None
    if int(payload.refund_tokens or 0) > 0:
        try:
            if ledger_ref_exists(reason="admin_generation_refund", ref_id=gen_id):
                refund_ledger_id = "already_refunded"
            else:
                refund_ledger_id = add_tokens(
                    user_id,
                    int(payload.refund_tokens),
                    reason="admin_generation_refund",
                    ref_id=gen_id,
                    meta={"origin": "nabex_admin_panel", "generation_kind": kind_key, "comment": note},
                )
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Статус сброшен, но возврат токенов не прошёл: {e}")
    _admin_log_action(
        action="generation_mark_failed",
        target_user_id=user_id,
        target_type=f"generation:{kind_key}",
        target_id=gen_id,
        payload={"refund_tokens": int(payload.refund_tokens or 0), "admin_note": note},
        before=before,
        after=after,
    )
    return {"ok": True, "kind": kind_key, "generation_id": gen_id, "user_id": user_id, "refund_ledger_id": refund_ledger_id}

# ==========================================================
# Nabex Admin Statistics
# - active generators site + Telegram bot via bot_balance_ledger
# - total generation charges by AI/model/reason
# - series for 24h and 30d graphs
# ==========================================================

_STAT_EXCLUDE_REASON_RE = re.compile(r"(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)", re.I)
_STAT_REAL_ACTIVE_MIN_TOKENS = 5
_STAT_REAL_ACTIVE_MIN_GENERATIONS = 2
_STAT_TZ_NAME = "Europe/Moscow"


def _admin_stats_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo(_STAT_TZ_NAME)
        except Exception:
            pass
    # Moscow is UTC+3 and currently has no daylight saving switch.
    return timezone(timedelta(hours=3))


def _parse_admin_stats_date_msk(value: Optional[str], fallback_start_local: datetime) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        return fallback_start_local
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        raise HTTPException(status_code=400, detail="date_msk must be YYYY-MM-DD")
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="date_msk must be a valid date YYYY-MM-DD")
    return fallback_start_local.replace(year=parsed.year, month=parsed.month, day=parsed.day)


def _admin_stats_period_bounds(period: str, date_msk: Optional[str] = None) -> tuple[datetime, datetime, datetime, datetime, str]:
    """Return UTC and local-Moscow period bounds.

    day   = selected Moscow calendar day, 00:00 inclusive to next day 00:00 exclusive.
    month = last 30 Moscow calendar days ending at selected/current Moscow day.

    This intentionally avoids the old rolling-window behavior where the left graph
    shifted every hour.
    """
    tz = _admin_stats_tz()
    now_local = datetime.now(tz)
    today_start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    selected_start_local = _parse_admin_stats_date_msk(date_msk, today_start_local)
    if str(period or "day").strip().lower() == "month":
        since_local = selected_start_local - timedelta(days=29)
        until_local = selected_start_local + timedelta(days=1)
        label = f"{since_local.strftime('%d.%m.%Y')} — {(until_local - timedelta(seconds=1)).strftime('%d.%m.%Y')}, МСК"
    else:
        since_local = selected_start_local
        until_local = selected_start_local + timedelta(days=1)
        label = f"{since_local.strftime('%d.%m.%Y')}, МСК"
    return (
        since_local.astimezone(timezone.utc),
        until_local.astimezone(timezone.utc),
        since_local,
        until_local,
        label,
    )


def _admin_stats_label(dt: datetime) -> str:
    return dt.astimezone(_admin_stats_tz()).strftime("%d.%m.%Y %H:%M МСК")


def _parse_admin_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _admin_iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_generation_charge_reason(reason: Any) -> bool:
    r = str(reason or "").strip()
    if not r:
        return False
    if _STAT_EXCLUDE_REASON_RE.search(r):
        return False
    return True


def _admin_ai_label_from_reason(reason: Any, meta: Optional[Dict[str, Any]] = None) -> str:
    r = str(reason or "").strip().lower()
    m = meta if isinstance(meta, dict) else {}
    raw_ai = str(m.get("ai") or m.get("model") or m.get("provider") or "").strip()
    joined = f"{r} {raw_ai.lower()}"
    if "seedance" in joined:
        return "Seedance"
    if "pixverse" in joined:
        return "PixVerse"
    if "grok" in joined:
        return "Grok Video"
    if "kling" in joined:
        return "Kling"
    if "sora" in joined:
        return "Sora"
    if "veo" in joined:
        return "Veo"
    if "midjourney" in joined or "legnext" in joined:
        return "Midjourney"
    if "nano_banana_pro_new" in joined:
        return "Nano Banana Pro NEW"
    if "nano_banana_pro" in joined:
        return "Nano Banana Pro"
    if "nano_banana_2" in joined:
        return "Nano Banana 2"
    if "nano_banana" in joined:
        return "Nano Banana"
    if "gpt_image" in joined or "gpt-image" in joined:
        return "GPT Image"
    if "seedream" in joined:
        return "Seedream"
    if "flux" in joined:
        return "Flux"
    if "topaz_video" in joined:
        return "Topaz Video"
    if "topaz_image" in joined:
        return "Topaz Image"
    if "suno" in joined:
        return "Suno"
    if "udio" in joined:
        return "Udio"
    if "eleven" in joined or "tts" in joined or "voice" in joined:
        return "Voice / TTS"
    if "site_builder" in joined or "website" in joined:
        return "Создание сайтов"
    if raw_ai:
        return raw_ai[:80]
    return (str(reason or "unknown").replace("_", " ").strip() or "unknown")[:80]


def _admin_source_from_meta(meta: Optional[Dict[str, Any]]) -> str:
    m = meta if isinstance(meta, dict) else {}
    origin = str(m.get("origin") or m.get("source") or "").lower()
    if "telegram" in origin or origin.startswith("tg") or "_tg" in origin:
        return "telegram"
    if "workspace" in origin or "site" in origin or "web" in origin:
        return "site"
    return "unknown"


def _fetch_admin_ledger_rows_for_stats(*, since: datetime, until: datetime, max_rows: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    page_size = 1000
    offset = 0
    limit_total = max(1, min(int(max_rows or 10000), 50000))
    sb = _admin_sb()
    while len(rows) < limit_total:
        end = min(offset + page_size - 1, limit_total - 1)
        try:
            res = (
                sb.table("bot_balance_ledger")
                .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
                .lt("delta_tokens", 0)
                .gte("created_at", _admin_iso_z(since))
                .lt("created_at", _admin_iso_z(until))
                .order("created_at", desc=False)
                .range(offset, end)
                .execute()
            )
            batch = list(getattr(res, "data", None) or [])
        except Exception:
            # Fallback for schemas or PostgREST versions that are picky about filters/order.
            try:
                res = (
                    sb.table("bot_balance_ledger")
                    .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
                    .order("created_at", desc=False)
                    .range(offset, end)
                    .execute()
                )
                batch = [
                    row for row in (list(getattr(res, "data", None) or []))
                    if _safe_int((row or {}).get("delta_tokens")) < 0
                    and (dt := _parse_admin_dt((row or {}).get("created_at"))) is not None
                    and since <= dt < until
                ]
            except Exception:
                break
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows[:limit_total]



_PAYMENT_STATS_REASONS = {"yookassa_topup", "yookassa_subscription", "tbank_topup", "tbank_subscription"}
_PAYMENT_STATS_PACK_RUB_BY_TOKENS = {
    5: 60,
    20: 200,
    60: 550,
    100: 890,
    200: 1700,
}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def _fetch_admin_payment_rows_for_stats(*, since: datetime, until: datetime, max_rows: int) -> List[Dict[str, Any]]:
    """Read positive ledger credits for completed YooKassa and T-Bank sales.

    Each provider writes a credit on successful application of a top-up or
    subscription. Pending or failed orders have no corresponding sale credit.
    """
    rows: List[Dict[str, Any]] = []
    page_size = 1000
    offset = 0
    limit_total = max(1, min(int(max_rows or 10000), 50000))
    sb = _admin_sb()
    reasons = sorted(_PAYMENT_STATS_REASONS)

    while len(rows) < limit_total:
        end = min(offset + page_size - 1, limit_total - 1)
        try:
            res = (
                sb.table("bot_balance_ledger")
                .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
                .gt("delta_tokens", 0)
                .in_("reason", reasons)
                .gte("created_at", _admin_iso_z(since))
                .lt("created_at", _admin_iso_z(until))
                .order("created_at", desc=False)
                .range(offset, end)
                .execute()
            )
            batch = list(getattr(res, "data", None) or [])
        except Exception:
            try:
                res = (
                    sb.table("bot_balance_ledger")
                    .select("id,telegram_user_id,delta_tokens,reason,ref_id,meta,created_at")
                    .order("created_at", desc=False)
                    .range(offset, end)
                    .execute()
                )
                batch = []
                for row in list(getattr(res, "data", None) or []):
                    reason = str((row or {}).get("reason") or "")
                    dt = _parse_admin_dt((row or {}).get("created_at"))
                    if (
                        _safe_int((row or {}).get("delta_tokens")) > 0
                        and reason in _PAYMENT_STATS_REASONS
                        and dt is not None
                        and since <= dt < until
                    ):
                        batch.append(row)
            except Exception:
                break

        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    return rows[:limit_total]


def _admin_payment_amount_rub(row: Dict[str, Any]) -> float:
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}

    for key in ("amount_rub", "rub", "amount"):
        amount = _safe_float(meta.get(key), 0.0)
        if amount > 0:
            return amount

    metadata = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
    for key in ("amount_rub", "rub", "amount"):
        amount = _safe_float(metadata.get(key), 0.0)
        if amount > 0:
            return amount

    if row.get("reason") in {"tbank_topup", "tbank_subscription"}:
        return 0.0

    tokens = _safe_int(meta.get("tokens")) or _safe_int(row.get("delta_tokens"))
    if tokens > 0:
        pack_amount = _PAYMENT_STATS_PACK_RUB_BY_TOKENS.get(tokens)
        if pack_amount is not None:
            return float(pack_amount)

    return 0.0


def _admin_payment_id(row: Dict[str, Any]) -> str:
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    for key in ("payment_id", "ref_tag"):
        value = str(meta.get(key) or "").strip()
        if value:
            return value[:180]
    return str(row.get("ref_id") or row.get("id") or "")[:180]

def _fetch_admin_free_usage_rows_for_stats(*, since: datetime, until: datetime, max_rows: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    page_size = 1000
    offset = 0
    limit_total = max(1, min(int(max_rows or 10000), 50000))
    sb = _admin_sb()
    while len(rows) < limit_total:
        end = min(offset + page_size - 1, limit_total - 1)
        try:
            res = (
                sb.table("free_usage_events")
                .select("id,user_id,telegram_user_id,workspace_account_id,source,service,model,mode,status,ref_id,meta,created_at")
                .eq("status", "completed")
                .gte("created_at", _admin_iso_z(since))
                .lt("created_at", _admin_iso_z(until))
                .order("created_at", desc=False)
                .range(offset, end)
                .execute()
            )
            batch = list(getattr(res, "data", None) or [])
        except Exception as exc:
            # Таблица может быть ещё не создана на первом деплое — не ломаем админку.
            try:
                print(f"[admin_stats] free_usage_events skipped: {exc}", flush=True)
            except Exception:
                pass
            break
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows[:limit_total]


def _admin_ai_label_from_free_event(row: Dict[str, Any]) -> str:
    service = str((row or {}).get("service") or "").strip()
    model = str((row or {}).get("model") or "").strip()
    joined = f"{service} {model}".lower()
    service_low = service.lower()
    if "claude-opus-4-7" in joined or "opus 4.7" in joined or service_low == "claude opus 4.7":
        return "Claude Opus 4.7"
    if "claude-sonnet-5" in joined or "sonnet 5" in joined or service_low == "claude sonnet 5":
        return "Claude Sonnet 5"
    if "claude-sonnet-4-6" in joined or "sonnet 4.6" in joined or service_low == "claude sonnet 4.6":
        return "Claude Sonnet 4.6"
    if "claude" in joined:
        return "Claude"
    if "chatgpt" in joined or "openai" in joined or "gpt" in joined:
        return "ChatGPT"
    return (service or model or "Бесплатный ИИ")[:80]


def _free_event_user_id(row: Dict[str, Any], user_map: Dict[int, int]) -> int:
    source = str((row or {}).get("source") or "").strip().lower()
    preferred_keys = ("telegram_user_id", "user_id", "workspace_account_id") if source == "telegram" else ("workspace_account_id", "user_id", "telegram_user_id")
    for key in preferred_keys:
        value = _safe_int((row or {}).get(key))
        if value > 0:
            return int(user_map.get(value, value))
    meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
    for key in ("workspace_user_id", "account_id", "workspace_id", "telegram_user_id"):
        value = _safe_int(meta.get(key))
        if value > 0:
            return int(user_map.get(value, value))
    return 0


def _chunk_admin_ids(values: List[int], size: int = 500) -> List[List[int]]:
    unique = sorted({int(v) for v in values if _safe_int(v) > 0})
    return [unique[i:i + size] for i in range(0, len(unique), size)]


def _build_admin_canonical_user_map(raw_user_ids: List[int]) -> Dict[int, int]:
    """
    Collapse duplicate identities for stats:
    - workspace_accounts.id is the canonical account id
    - workspace_accounts.telegram_user_id is mapped to the same account id

    Without this, one real client can be counted twice: once from the site
    workspace account and once from the Telegram id.
    """
    ids = sorted({int(v) for v in raw_user_ids if _safe_int(v) > 0})
    mapping: Dict[int, int] = {uid: uid for uid in ids}
    if not ids:
        return mapping

    sb = _admin_sb()
    seen_accounts: Dict[int, Dict[str, Any]] = {}

    def absorb(rows: List[Dict[str, Any]]) -> None:
        for row in rows:
            account_id = _safe_int((row or {}).get("id"))
            if account_id <= 0:
                continue
            seen_accounts[account_id] = row or {}

    for chunk in _chunk_admin_ids(ids, 500):
        try:
            res = sb.table("workspace_accounts").select("id,telegram_user_id").in_("id", chunk).execute()
            absorb(list(getattr(res, "data", None) or []))
        except Exception:
            pass
        try:
            res = sb.table("workspace_accounts").select("id,telegram_user_id").in_("telegram_user_id", chunk).execute()
            absorb(list(getattr(res, "data", None) or []))
        except Exception:
            pass

    for row in seen_accounts.values():
        account_id = _safe_int(row.get("id"))
        if account_id <= 0:
            continue
        mapping[account_id] = account_id
        tg_id = _safe_int(row.get("telegram_user_id"))
        if tg_id > 0:
            mapping[tg_id] = account_id

    return mapping


def _canonical_admin_user_id(row: Dict[str, Any], user_map: Dict[int, int]) -> int:
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}

    # Prefer explicit workspace/account id when workers stored it in meta.
    for key in ("workspace_user_id", "account_id", "workspace_id"):
        value = _safe_int(meta.get(key))
        if value > 0:
            return int(user_map.get(value, value))

    uid = _safe_int(row.get("telegram_user_id"))
    if uid > 0:
        return int(user_map.get(uid, uid))

    # Last fallback: if only Telegram id is stored inside meta.
    meta_tg = _safe_int(meta.get("telegram_user_id"))
    if meta_tg > 0:
        return int(user_map.get(meta_tg, meta_tg))

    return 0


def _bucket_label(dt: datetime, *, period: str) -> str:
    local_dt = dt.astimezone(_admin_stats_tz())
    if period == "month":
        return local_dt.strftime("%d.%m")
    return local_dt.strftime("%H:00")


def _make_empty_buckets(*, since: datetime, until: datetime, period: str) -> List[Dict[str, Any]]:
    buckets: List[Dict[str, Any]] = []
    tz = _admin_stats_tz()
    since_local = since.astimezone(tz)
    until_local_exclusive = until.astimezone(tz)
    last_local = until_local_exclusive - timedelta(microseconds=1)

    if period == "month":
        cur = since_local.replace(hour=0, minute=0, second=0, microsecond=0)
        last = last_local.replace(hour=0, minute=0, second=0, microsecond=0)
        while cur <= last:
            buckets.append({"key": cur.strftime("%Y-%m-%d"), "label": cur.strftime("%d.%m"), "count": 0, "tokens": 0, "users_set": set()})
            cur += timedelta(days=1)
    else:
        cur = since_local.replace(minute=0, second=0, microsecond=0)
        last = last_local.replace(minute=0, second=0, microsecond=0)
        while cur <= last:
            buckets.append({"key": cur.strftime("%Y-%m-%dT%H"), "label": cur.strftime("%H:00"), "count": 0, "tokens": 0, "users_set": set()})
            cur += timedelta(hours=1)
    return buckets





# ==========================================================
# Nabex Admin Client Growth
# - total clients site + Telegram bot without duplicate Telegram-login users
# - new clients by period/day/7d/30d
# - active Telegram/site users for the selected admin period
# ==========================================================


def _fetch_admin_table_rows(table: str, select: str = "*", *, max_rows: int = 50000, order_col: Optional[str] = None) -> List[Dict[str, Any]]:
    """Small paginated helper for admin statistics.

    It intentionally does not use service-side count because different supabase-py
    versions handle `count="exact"` differently. We only fetch narrow columns here.
    """
    rows: List[Dict[str, Any]] = []
    page_size = 1000
    offset = 0
    limit_total = max(1, min(int(max_rows or 50000), 200000))
    sb = _admin_sb()
    while len(rows) < limit_total:
        end = min(offset + page_size - 1, limit_total - 1)
        try:
            q = sb.table(table).select(select)
            if order_col:
                q = q.order(order_col, desc=False)
            res = q.range(offset, end).execute()
            batch = list(getattr(res, "data", None) or [])
        except Exception as exc:
            try:
                print(f"[admin_client_growth] {table} skipped: {exc}", flush=True)
            except Exception:
                pass
            break
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows[:limit_total]


def _admin_client_key_from_tg(telegram_user_id: Any) -> str:
    tg_id = _safe_int(telegram_user_id)
    return f"tg:{tg_id}" if tg_id > 0 else ""


def _admin_client_key_from_site(row: Dict[str, Any]) -> str:
    tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
    if tg_key:
        return tg_key
    account_id = _safe_int((row or {}).get("id"))
    return f"site:{account_id}" if account_id > 0 else ""


def _admin_site_account_key(row: Dict[str, Any]) -> str:
    account_id = _safe_int((row or {}).get("id"))
    return f"site_account:{account_id}" if account_id > 0 else _admin_client_key_from_site(row)


def _first_admin_dt(row: Dict[str, Any], *keys: str) -> Optional[datetime]:
    for key in keys:
        dt = _parse_admin_dt((row or {}).get(key))
        if dt is not None:
            return dt
    return None


def _admin_day_event_dt(row: Dict[str, Any]) -> Optional[datetime]:
    dt = _parse_admin_dt((row or {}).get("first_event_at"))
    if dt is not None:
        return dt
    day_raw = str((row or {}).get("day") or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day_raw):
        return None
    try:
        local_dt = datetime.strptime(day_raw, "%Y-%m-%d").replace(tzinfo=_admin_stats_tz())
        return local_dt.astimezone(timezone.utc)
    except Exception:
        return None


def _admin_dt_in_period(dt: Optional[datetime], since: datetime, until: datetime) -> bool:
    return dt is not None and since <= dt < until


def _admin_client_series_empty(since_local: datetime, until_local: datetime, *, period: str) -> tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    buckets: List[Dict[str, Any]] = []
    if period == "month":
        cur = since_local.replace(hour=0, minute=0, second=0, microsecond=0)
        step = timedelta(days=1)
        fmt_key = "%Y-%m-%d"
        fmt_label = "%d.%m"
    else:
        cur = since_local.replace(minute=0, second=0, microsecond=0)
        step = timedelta(hours=1)
        fmt_key = "%Y-%m-%dT%H"
        fmt_label = "%H:00"

    while cur < until_local:
        buckets.append({
            "key": cur.strftime(fmt_key),
            "label": cur.strftime(fmt_label),
            "new_tg_keys": set(),
            "new_site_account_keys": set(),
            "new_unique_keys": set(),
            "active_tg_keys": set(),
            "active_site_account_keys": set(),
            "active_unique_keys": set(),
        })
        cur += step
    return buckets, {str(b["key"]): b for b in buckets}


def _admin_client_bucket_key(dt: datetime, *, period: str) -> str:
    local_dt = dt.astimezone(_admin_stats_tz())
    if period == "month":
        return local_dt.strftime("%Y-%m-%d")
    return local_dt.strftime("%Y-%m-%dT%H")


def _admin_add_key_to_bucket(
    bucket_index: Dict[str, Dict[str, Any]],
    dt: Optional[datetime],
    *,
    period: str,
    key: str,
    field: str,
) -> None:
    if not key or dt is None:
        return
    bucket = bucket_index.get(_admin_client_bucket_key(dt, period=period))
    if bucket is not None:
        bucket[field].add(key)


def _admin_count_new_window(bot_rows: List[Dict[str, Any]], site_rows: List[Dict[str, Any]], *, since: datetime, until: datetime) -> Dict[str, int]:
    unique_first: Dict[str, datetime] = {}
    new_tg = 0
    new_site = 0

    for row in bot_rows:
        key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
        dt = _first_admin_dt(row, "first_seen_at", "created_at")
        if key and dt is not None:
            old = unique_first.get(key)
            if old is None or dt < old:
                unique_first[key] = dt
            if since <= dt < until:
                new_tg += 1

    for row in site_rows:
        key = _admin_client_key_from_site(row)
        dt = _first_admin_dt(row, "created_at")
        if key and dt is not None:
            old = unique_first.get(key)
            if old is None or dt < old:
                unique_first[key] = dt
            if since <= dt < until:
                new_site += 1

    return {
        "telegram": int(new_tg),
        "site": int(new_site),
        "unique": int(sum(1 for dt in unique_first.values() if since <= dt < until)),
    }


def _admin_site_row_by_any_id(site_rows: List[Dict[str, Any]]) -> tuple[Dict[int, Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    by_account: Dict[int, Dict[str, Any]] = {}
    by_tg: Dict[int, Dict[str, Any]] = {}
    for row in site_rows:
        account_id = _safe_int((row or {}).get("id"))
        tg_id = _safe_int((row or {}).get("telegram_user_id"))
        if account_id > 0:
            by_account[account_id] = row
        if tg_id > 0:
            by_tg[tg_id] = row
    return by_account, by_tg


@router.get("/admin/client-growth")
async def partner_admin_client_growth(
    request: Request,
    period: str = Query("day", pattern="^(day|month)$"),
    date_msk: Optional[str] = Query(None, max_length=10),
    max_rows: int = Query(100000, ge=1000, le=200000),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)

    period_key = str(period or "day").strip().lower()
    if period_key not in {"day", "month"}:
        period_key = "day"

    since, until, since_local, until_local, period_label = _admin_stats_period_bounds(period_key, date_msk=date_msk)
    tz = _admin_stats_tz()
    today_start_local = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    today_until_local = today_start_local + timedelta(days=1)
    today_since = today_start_local.astimezone(timezone.utc)
    today_until = today_until_local.astimezone(timezone.utc)
    days_7_since = (today_start_local - timedelta(days=6)).astimezone(timezone.utc)
    days_30_since = (today_start_local - timedelta(days=29)).astimezone(timezone.utc)

    bot_rows = _fetch_admin_table_rows(
        "bot_users",
        "id,telegram_user_id,first_seen_at,created_at,last_seen_at,updated_at",
        max_rows=max_rows,
        order_col="first_seen_at",
    )
    site_rows = _fetch_admin_table_rows(
        "workspace_accounts",
        "id,telegram_user_id,email,created_at,last_login_at,updated_at,google_email",
        max_rows=max_rows,
        order_col="created_at",
    )
    daily_rows = _fetch_admin_table_rows(
        "bot_daily_active",
        "day,telegram_user_id,first_event_at",
        max_rows=max_rows,
        order_col="day",
    )

    bot_tg_keys = {_admin_client_key_from_tg((row or {}).get("telegram_user_id")) for row in bot_rows}
    bot_tg_keys.discard("")
    site_account_keys = {_admin_site_account_key(row) for row in site_rows}
    site_account_keys.discard("")
    site_client_keys = {_admin_client_key_from_site(row) for row in site_rows}
    site_client_keys.discard("")
    site_tg_keys = {_admin_client_key_from_tg((row or {}).get("telegram_user_id")) for row in site_rows if _safe_int((row or {}).get("telegram_user_id")) > 0}
    site_tg_keys.discard("")

    unique_client_keys = set(bot_tg_keys) | set(site_client_keys)
    linked_tg_keys = set(site_tg_keys)
    telegram_only_keys = set(bot_tg_keys) - set(site_tg_keys)
    site_only_keys = {_admin_client_key_from_site(row) for row in site_rows if _safe_int((row or {}).get("telegram_user_id")) <= 0}
    site_only_keys.discard("")

    unique_first: Dict[str, datetime] = {}
    for row in bot_rows:
        key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
        dt = _first_admin_dt(row, "first_seen_at", "created_at")
        if key and dt is not None:
            old = unique_first.get(key)
            if old is None or dt < old:
                unique_first[key] = dt
    for row in site_rows:
        key = _admin_client_key_from_site(row)
        dt = _first_admin_dt(row, "created_at")
        if key and dt is not None:
            old = unique_first.get(key)
            if old is None or dt < old:
                unique_first[key] = dt

    buckets, bucket_index = _admin_client_series_empty(since_local, until_local, period=period_key)

    for row in bot_rows:
        tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
        dt = _first_admin_dt(row, "first_seen_at", "created_at")
        if _admin_dt_in_period(dt, since, until):
            _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="new_tg_keys")
            # True new unique clients are counted by the earliest known entry point.
            first_dt = unique_first.get(tg_key)
            if _admin_dt_in_period(first_dt, since, until):
                _admin_add_key_to_bucket(bucket_index, first_dt, period=period_key, key=tg_key, field="new_unique_keys")

    for row in site_rows:
        site_account_key = _admin_site_account_key(row)
        client_key = _admin_client_key_from_site(row)
        dt = _first_admin_dt(row, "created_at")
        if _admin_dt_in_period(dt, since, until):
            _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=site_account_key, field="new_site_account_keys")
            # True new unique clients are counted by the earliest known entry point.
            first_dt = unique_first.get(client_key)
            if _admin_dt_in_period(first_dt, since, until):
                _admin_add_key_to_bucket(bucket_index, first_dt, period=period_key, key=client_key, field="new_unique_keys")

    active_tg_keys = set()
    active_site_account_keys = set()
    active_unique_keys = set()
    site_by_account, site_by_tg = _admin_site_row_by_any_id(site_rows)

    for row in daily_rows:
        tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
        dt = _admin_day_event_dt(row)
        if tg_key and _admin_dt_in_period(dt, since, until):
            active_tg_keys.add(tg_key)
            active_unique_keys.add(tg_key)
            _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_tg_keys")
            _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_unique_keys")

    for row in site_rows:
        dt = _first_admin_dt(row, "last_login_at")
        if _admin_dt_in_period(dt, since, until):
            site_account_key = _admin_site_account_key(row)
            client_key = _admin_client_key_from_site(row)
            if site_account_key:
                active_site_account_keys.add(site_account_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=site_account_key, field="active_site_account_keys")
            if client_key:
                active_unique_keys.add(client_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=client_key, field="active_unique_keys")

    free_rows = _fetch_admin_free_usage_rows_for_stats(since=since, until=until, max_rows=max_rows)
    paid_rows = _fetch_admin_ledger_rows_for_stats(since=since, until=until, max_rows=max_rows)

    for row in free_rows:
        source = str((row or {}).get("source") or "").strip().lower()
        dt = _parse_admin_dt((row or {}).get("created_at"))
        if not _admin_dt_in_period(dt, since, until):
            continue
        if source == "telegram":
            tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id") or (row or {}).get("user_id"))
            if tg_key:
                active_tg_keys.add(tg_key)
                active_unique_keys.add(tg_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_tg_keys")
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_unique_keys")
        else:
            account_id = _safe_int((row or {}).get("workspace_account_id")) or _safe_int((row or {}).get("user_id"))
            site_row = site_by_account.get(account_id) or site_by_tg.get(account_id) or {"id": account_id}
            site_account_key = _admin_site_account_key(site_row)
            client_key = _admin_client_key_from_site(site_row)
            if site_account_key:
                active_site_account_keys.add(site_account_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=site_account_key, field="active_site_account_keys")
            if client_key:
                active_unique_keys.add(client_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=client_key, field="active_unique_keys")

    for row in paid_rows:
        meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
        source = _admin_source_from_meta(meta)
        dt = _parse_admin_dt((row or {}).get("created_at"))
        if not _admin_dt_in_period(dt, since, until):
            continue
        if source == "site":
            account_id = _safe_int(meta.get("workspace_user_id")) or _safe_int(meta.get("account_id")) or _safe_int(meta.get("workspace_id"))
            tg_id = _safe_int((row or {}).get("telegram_user_id"))
            site_row = site_by_account.get(account_id) or site_by_tg.get(tg_id) or {"id": account_id or tg_id}
            site_account_key = _admin_site_account_key(site_row)
            client_key = _admin_client_key_from_site(site_row)
            if site_account_key:
                active_site_account_keys.add(site_account_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=site_account_key, field="active_site_account_keys")
            if client_key:
                active_unique_keys.add(client_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=client_key, field="active_unique_keys")
        elif source == "telegram":
            tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
            if tg_key:
                active_tg_keys.add(tg_key)
                active_unique_keys.add(tg_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_tg_keys")
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_unique_keys")
        else:
            tg_key = _admin_client_key_from_tg((row or {}).get("telegram_user_id"))
            if tg_key:
                active_unique_keys.add(tg_key)
                _admin_add_key_to_bucket(bucket_index, dt, period=period_key, key=tg_key, field="active_unique_keys")

    series: List[Dict[str, Any]] = []
    for bucket in buckets:
        series.append({
            "key": bucket["key"],
            "label": bucket["label"],
            "new_tg": len(bucket["new_tg_keys"]),
            "new_site": len(bucket["new_site_account_keys"]),
            "new_unique": len(bucket["new_unique_keys"]),
            "active_tg": len(bucket["active_tg_keys"]),
            "active_site": len(bucket["active_site_account_keys"]),
            "active_unique": len(bucket["active_unique_keys"]),
        })

    new_today = _admin_count_new_window(bot_rows, site_rows, since=today_since, until=today_until)
    new_7 = _admin_count_new_window(bot_rows, site_rows, since=days_7_since, until=today_until)
    new_30 = _admin_count_new_window(bot_rows, site_rows, since=days_30_since, until=today_until)
    new_period = _admin_count_new_window(bot_rows, site_rows, since=since, until=until)

    return {
        "ok": True,
        "period": period_key,
        "timezone": _STAT_TZ_NAME,
        "date_msk": since_local.strftime("%Y-%m-%d") if period_key == "day" else None,
        "period_label": period_label,
        "since": _admin_iso_z(since),
        "until": _admin_iso_z(until),
        "since_label_msk": _admin_stats_label(since),
        "until_label_msk": _admin_stats_label(until - timedelta(seconds=1)),
        "source": "bot_users + workspace_accounts + bot_daily_active + free_usage_events + bot_balance_ledger",
        "note": "Уникальные клиенты склеиваются по workspace_accounts.telegram_user_id. Telegram-прирост считается по bot_users.first_seen_at, сайт — по workspace_accounts.created_at. Время — календарные сутки по МСК.",
        "totals": {
            "unique_clients": len(unique_client_keys),
            "telegram_users": len(bot_tg_keys),
            "site_accounts": len(site_account_keys),
            "telegram_only": len(telegram_only_keys),
            "site_only": len(site_only_keys),
            "linked_tg_site": len(linked_tg_keys),
        },
        "new": {
            "period": new_period,
            "today": new_today,
            "last_7_days": new_7,
            "last_30_days": new_30,
        },
        "active": {
            "period_telegram": len(active_tg_keys),
            "period_site": len(active_site_account_keys),
            "period_unique": len(active_unique_keys),
        },
        "series": series,
        "rows_scanned": {
            "bot_users": len(bot_rows),
            "workspace_accounts": len(site_rows),
            "bot_daily_active": len(daily_rows),
            "free_usage_events_period": len(free_rows),
            "paid_ledger_period": len(paid_rows),
        },
        "truncated": len(bot_rows) >= max_rows or len(site_rows) >= max_rows or len(daily_rows) >= max_rows,
    }

@router.get("/admin/payments/stats")
async def partner_admin_payments_stats(
    request: Request,
    period: str = Query("day", pattern="^(day|month)$"),
    date_msk: Optional[str] = Query(None),
    max_rows: int = Query(20000, ge=1, le=50000),
    x_admin_token: Optional[str] = Header(None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    period_key = str(period or "day").strip().lower()
    since, until, since_local, until_local, period_label = _admin_stats_period_bounds(period_key, date_msk=date_msk)
    rows = _fetch_admin_payment_rows_for_stats(since=since, until=until, max_rows=max_rows)

    raw_user_ids = [_safe_int((row or {}).get("telegram_user_id")) for row in rows]
    user_map = _build_admin_canonical_user_map(raw_user_ids)

    total_rub = 0.0
    total_tokens = 0
    users = set()
    items: List[Dict[str, Any]] = []

    for row in rows:
        reason = str(row.get("reason") or "")
        raw_uid = _safe_int(row.get("telegram_user_id"))
        uid = int(user_map.get(raw_uid, raw_uid)) if raw_uid > 0 else 0
        amount_rub = _admin_payment_amount_rub(row)
        tokens = _safe_int(row.get("delta_tokens"))
        dt = _parse_admin_dt(row.get("created_at")) or since

        total_rub += amount_rub
        total_tokens += max(0, tokens)
        if uid:
            users.add(uid)

        items.append({
            "created_at": row.get("created_at"),
            "created_at_msk": dt.astimezone(_admin_stats_tz()).strftime("%d.%m.%Y %H:%M"),
            "user_id": uid or raw_uid,
            "raw_user_id": raw_uid,
            "provider": reason.split("_", 1)[0],
            "reason": reason,
            "payment_type": "subscription" if reason.endswith("_subscription") else "topup",
            "plan_code": str(((row.get("meta") if isinstance(row.get("meta"), dict) else {}).get("plan_code") or "")).strip().lower(),
            "amount_rub": round(amount_rub, 2),
            "tokens": max(0, tokens),
            "payment_id": _admin_payment_id(row),
        })

    items.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)

    return {
        "ok": True,
        "period": period_key,
        "timezone": _STAT_TZ_NAME,
        "date_msk": since_local.strftime("%Y-%m-%d") if period_key == "day" else None,
        "period_label": period_label,
        "since": _admin_iso_z(since),
        "until": _admin_iso_z(until),
        "since_label_msk": _admin_stats_label(since),
        "until_label_msk": _admin_stats_label(until - timedelta(seconds=1)),
        "total_amount_rub": round(total_rub, 2),
        "payments_count": len(rows),
        "unique_payers": len(users),
        "tokens_sold": int(total_tokens),
        "items": items[:200],
        "source": "bot_balance_ledger: " + " + ".join(sorted(_PAYMENT_STATS_REASONS)),
        "note": "Считаются успешные рублёвые оплаты YooKassa и Т-Кассы: пополнения токенов и покупки тарифов.",
    }

@router.get("/admin/stats")
async def partner_admin_stats(
    request: Request,
    period: str = Query("day", pattern="^(day|month)$"),
    date_msk: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    max_rows: int = Query(10000, ge=100, le=50000),
    x_admin_token: Optional[str] = Header(None),
) -> Dict[str, Any]:
    _require_admin(request, x_admin_token)
    period_key = str(period or "day").strip().lower()
    since, until, since_local, until_local, period_label = _admin_stats_period_bounds(period_key, date_msk=date_msk)

    raw_paid_rows = _fetch_admin_ledger_rows_for_stats(since=since, until=until, max_rows=max_rows)
    paid_rows: List[Dict[str, Any]] = []
    for row in raw_paid_rows:
        if not _is_generation_charge_reason((row or {}).get("reason")):
            continue
        dt = _parse_admin_dt((row or {}).get("created_at"))
        if not dt or dt < since or dt >= until:
            continue
        paid_rows.append(row)

    free_rows = _fetch_admin_free_usage_rows_for_stats(since=since, until=until, max_rows=max_rows)

    raw_user_ids: List[int] = []
    for row in paid_rows:
        raw_uid = _safe_int((row or {}).get("telegram_user_id"))
        if raw_uid > 0:
            raw_user_ids.append(raw_uid)
        meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
        for key in ("workspace_user_id", "account_id", "workspace_id", "telegram_user_id"):
            meta_uid = _safe_int(meta.get(key))
            if meta_uid > 0:
                raw_user_ids.append(meta_uid)
    for row in free_rows:
        for key in ("user_id", "telegram_user_id", "workspace_account_id"):
            uid_value = _safe_int((row or {}).get(key))
            if uid_value > 0:
                raw_user_ids.append(uid_value)
        meta = (row or {}).get("meta") if isinstance((row or {}).get("meta"), dict) else {}
        for key in ("workspace_user_id", "account_id", "workspace_id", "telegram_user_id"):
            meta_uid = _safe_int(meta.get(key))
            if meta_uid > 0:
                raw_user_ids.append(meta_uid)

    user_map = _build_admin_canonical_user_map(raw_user_ids)

    users = set()
    raw_users = set()
    by_ai: Dict[str, Dict[str, Any]] = {}
    by_source: Dict[str, Dict[str, Any]] = {}
    by_reason: Dict[str, Dict[str, Any]] = {}
    buckets = _make_empty_buckets(since=since, until=until, period=period_key)
    bucket_index = {b["key"]: b for b in buckets}
    total_tokens = 0
    recent_24h_since = until - timedelta(hours=24)
    recent_24h_users = set()
    recent_24h_user_activity: Dict[int, Dict[str, int]] = {}
    user_activity: Dict[int, Dict[str, Any]] = {}

    def add_event(*, uid: int, raw_uid: int, tokens: int, label: str, source: str, reason: str, dt: datetime, created_at: Any, is_free: bool) -> None:
        nonlocal total_tokens
        if raw_uid:
            raw_users.add(raw_uid)
        if uid:
            users.add(uid)
        if not is_free:
            total_tokens += int(tokens or 0)
        local_dt = dt.astimezone(_admin_stats_tz())
        key = local_dt.strftime("%Y-%m-%d") if period_key == "month" else local_dt.strftime("%Y-%m-%dT%H")
        if key not in bucket_index:
            bucket_index[key] = {"key": key, "label": _bucket_label(dt, period=period_key), "count": 0, "tokens": 0, "users_set": set()}
            buckets.append(bucket_index[key])
        bucket_index[key]["count"] += 1
        bucket_index[key]["tokens"] += int(tokens or 0)
        if uid:
            bucket_index[key]["users_set"].add(uid)
            if dt >= recent_24h_since:
                recent_24h_users.add(uid)
                recent_slot = recent_24h_user_activity.setdefault(uid, {"count": 0, "tokens": 0})
                recent_slot["count"] += 1
                recent_slot["tokens"] += int(tokens or 0)
            user_slot = user_activity.setdefault(uid, {"user_id": uid, "raw_ids": set(), "count": 0, "tokens": 0, "free_count": 0, "paid_count": 0, "last_seen": None, "reasons": {}})
            if raw_uid:
                user_slot["raw_ids"].add(raw_uid)
            user_slot["count"] += 1
            user_slot["tokens"] += int(tokens or 0)
            if is_free:
                user_slot["free_count"] += 1
            else:
                user_slot["paid_count"] += 1
            user_slot["last_seen"] = max(str(user_slot.get("last_seen") or ""), str(created_at or "")) or created_at
            rdict = user_slot["reasons"]
            rdict[reason] = int(rdict.get(reason, 0)) + 1

        slot = by_ai.setdefault(label, {"label": label, "count": 0, "tokens": 0, "users_set": set()})
        slot["count"] += 1
        slot["tokens"] += int(tokens or 0)
        if uid:
            slot["users_set"].add(uid)

        source_slot = by_source.setdefault(source, {"label": source, "count": 0, "tokens": 0, "users_set": set()})
        source_slot["count"] += 1
        source_slot["tokens"] += int(tokens or 0)
        if uid:
            source_slot["users_set"].add(uid)

        reason_slot = by_reason.setdefault(reason, {"label": reason, "count": 0, "tokens": 0, "users_set": set()})
        reason_slot["count"] += 1
        reason_slot["tokens"] += int(tokens or 0)
        if uid:
            reason_slot["users_set"].add(uid)

    for row in paid_rows:
        raw_uid = _safe_int(row.get("telegram_user_id"))
        uid = _canonical_admin_user_id(row, user_map)
        tokens = abs(_safe_int(row.get("delta_tokens")))
        reason = str(row.get("reason") or "unknown")
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        label = _admin_ai_label_from_reason(reason, meta)
        source = _admin_source_from_meta(meta)
        dt = _parse_admin_dt(row.get("created_at")) or since
        add_event(uid=uid, raw_uid=raw_uid, tokens=tokens, label=label, source=source, reason=reason, dt=dt, created_at=row.get("created_at"), is_free=False)

    for row in free_rows:
        source = (str(row.get("source") or "site").strip().lower() or "site")[:40]
        raw_uid = _safe_int(row.get("telegram_user_id" if source == "telegram" else "workspace_account_id")) or _safe_int(row.get("user_id"))
        uid = _free_event_user_id(row, user_map)
        label = _admin_ai_label_from_free_event(row)
        mode = str(row.get("mode") or "chat").strip() or "chat"
        reason = f"free_{label.lower().replace(' ', '_')}_{mode}".replace("/", "_")[:120]
        dt = _parse_admin_dt(row.get("created_at")) or since
        add_event(uid=uid, raw_uid=raw_uid, tokens=0, label=label, source=source, reason=reason, dt=dt, created_at=row.get("created_at"), is_free=True)

    # После введения free_usage_events каждое событие — реальный запуск ИИ, поэтому
    # уникальных клиентов считаем по любому успешному событию, а не по порогу токенов.
    qualified_users = set(users)
    recent_24h_qualified_users = set(recent_24h_users)

    def finish_group(items: Dict[str, Dict[str, Any]], limit: int = 50) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in items.values():
            item_users = set(item["users_set"])
            out.append({
                "label": item["label"],
                "count": int(item["count"]),
                "tokens": int(item["tokens"]),
                "unique_users": len(item_users & qualified_users),
                "unique_users_raw": len(item_users),
            })
        out.sort(key=lambda x: int(x.get("count") or 0), reverse=True)
        return out[:limit]

    series = []
    for b in buckets:
        series.append({
            "key": b["key"],
            "label": b["label"],
            "count": int(b["count"]),
            "tokens": int(b["tokens"]),
            "unique_users": len(set(b["users_set"]) & qualified_users),
            "unique_users_raw": len(b["users_set"]),
        })
    series.sort(key=lambda x: str(x.get("key") or ""))

    bucket_user_counts = [int(x.get("unique_users") or 0) for x in series]
    avg_bucket_active_users = round((sum(bucket_user_counts) / len(bucket_user_counts)), 1) if bucket_user_counts else 0
    nonzero_bucket_user_counts = [x for x in bucket_user_counts if x > 0]
    avg_nonzero_bucket_active_users = round((sum(nonzero_bucket_user_counts) / len(nonzero_bucket_user_counts)), 1) if nonzero_bucket_user_counts else 0
    max_bucket_active_users = max(bucket_user_counts) if bucket_user_counts else 0

    top_users: List[Dict[str, Any]] = []
    for item in user_activity.values():
        reasons = item.get("reasons") if isinstance(item.get("reasons"), dict) else {}
        top_reason = ""
        if reasons:
            top_reason = sorted(reasons.items(), key=lambda kv: int(kv[1]), reverse=True)[0][0]
        raw_ids = sorted({int(x) for x in (item.get("raw_ids") or set()) if _safe_int(x) > 0})
        top_users.append({
            "user_id": int(item.get("user_id") or 0),
            "raw_ids": raw_ids[:6],
            "count": int(item.get("count") or 0),
            "free_count": int(item.get("free_count") or 0),
            "paid_count": int(item.get("paid_count") or 0),
            "tokens": int(item.get("tokens") or 0),
            "last_seen": item.get("last_seen"),
            "top_reason": top_reason,
            "is_real_active": int(item.get("user_id") or 0) in qualified_users,
        })
    top_users.sort(key=lambda x: (int(x.get("count") or 0), int(x.get("tokens") or 0)), reverse=True)

    total_paid_generations = len(paid_rows)
    total_free_generations = len(free_rows)
    return {
        "ok": True,
        "period": period_key,
        "timezone": _STAT_TZ_NAME,
        "date_msk": since_local.strftime("%Y-%m-%d") if period_key == "day" else None,
        "period_label": period_label,
        "since": _admin_iso_z(since),
        "until": _admin_iso_z(until),
        "since_label_msk": _admin_stats_label(since),
        "until_label_msk": _admin_stats_label(until - timedelta(seconds=1)),
        "source": "bot_balance_ledger_negative_charges + free_usage_events",
        "note": "Платные генерации считаются по отрицательным списаниям bot_balance_ledger. Бесплатные чаты ChatGPT/Claude считаются по free_usage_events. Время — календарные сутки по МСК.",
        "total_generations": total_paid_generations + total_free_generations,
        "paid_generations": total_paid_generations,
        "free_generations": total_free_generations,
        "free_chat_generations": total_free_generations,
        "active_users": len(qualified_users),
        "active_users_any_charge": len(users),
        "raw_active_users": len(raw_users),
        "normalized_user_duplicates": max(0, len(raw_users) - len(users)),
        "recent_24h_active_users": len(recent_24h_qualified_users),
        "recent_24h_active_users_any_charge": len(recent_24h_users),
        "real_active_min_tokens": 0,
        "real_active_min_generations": 1,
        "avg_bucket_active_users": avg_bucket_active_users,
        "avg_nonzero_bucket_active_users": avg_nonzero_bucket_active_users,
        "max_bucket_active_users": max_bucket_active_users,
        "total_tokens_spent": int(total_tokens),
        "rows_scanned": len(raw_paid_rows) + len(free_rows),
        "paid_rows_scanned": len(raw_paid_rows),
        "free_rows_scanned": len(free_rows),
        "rows_used": total_paid_generations + total_free_generations,
        "series": series,
        "by_ai": finish_group(by_ai, 80),
        "by_source": finish_group(by_source, 10),
        "by_reason": finish_group(by_reason, 80),
        "top_users": top_users[:80],
    }

