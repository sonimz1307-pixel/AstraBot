"""Durable KIE usage capture and isolated analytics ingestion for Nano Banana 3.

No cost is converted to RUB here: KIE credits are retained in their native unit.
No database connection or secret is opened by this module.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


USAGE_SOURCE = "kie_jobs_recordInfo"
USAGE_UNIT = "kie_credit"
MODEL = "nano-banana-3"
PROVIDER = "kie"
CHARGE_REASON = "nano_banana_3"


class UsageEvidenceConflict(ValueError):
    pass


def _timestamp(task: dict) -> str:
    for key in ("completeTime", "updateTime"):
        raw = task.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
            return datetime.fromtimestamp(raw / 1000, tz=timezone.utc).isoformat()
    return datetime.now(timezone.utc).isoformat()


def normalize_usage(task: dict, *, expected_task_id: str, resolution: str) -> dict:
    if not isinstance(task, dict):
        raise ValueError("KIE task details must be a mapping")
    task_id = str(task.get("taskId") or expected_task_id).strip()
    if not task_id or task_id != str(expected_task_id).strip():
        raise UsageEvidenceConflict("KIE task ID does not match the saved task")
    model = str(task.get("model") or MODEL).strip()
    if model != MODEL:
        raise UsageEvidenceConflict("KIE task model does not match Nano Banana 3")
    size = str(resolution or "").strip().upper()
    if size not in {"1K", "2K", "4K", "8K"}:
        raise ValueError("Unsupported Nano Banana 3 resolution")
    raw_credits = task.get("creditsConsumed")
    credits = None
    if raw_credits is not None:
        if isinstance(raw_credits, bool) or not isinstance(raw_credits, (int, float, Decimal)):
            raise ValueError("KIE creditsConsumed must be numeric")
        try:
            credits = Decimal(str(raw_credits))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("KIE creditsConsumed must be numeric") from None
        if not credits.is_finite() or credits < 0:
            raise ValueError("KIE creditsConsumed must be finite and nonnegative")
    return {
        "provider": PROVIDER,
        "model": MODEL,
        "provider_task_id": task_id,
        "status": "success",
        "credits_consumed": credits,
        "usage_unit": USAGE_UNIT,
        "resolution": size,
        "observed_at": _timestamp(task),
        "source": USAGE_SOURCE,
    }


def _decode(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str):
        raise UsageEvidenceConflict("Stored provider usage evidence is invalid")
    try:
        value = json.loads(raw)
    except Exception as exc:
        raise UsageEvidenceConflict("Stored provider usage evidence is invalid") from exc
    if not isinstance(value, dict):
        raise UsageEvidenceConflict("Stored provider usage evidence is invalid")
    return value


async def persist_usage_state(redis, job: dict, usage: dict) -> dict:
    generation_id = str(job.get("generation_id") or "").strip()
    if not generation_id:
        raise ValueError("Generation ID is required for usage evidence")
    expected = {
        "provider": PROVIDER, "model": MODEL,
        "provider_task_id": str(job.get("resume_task_id") or usage.get("provider_task_id") or "").strip(),
        "status": "success", "usage_unit": USAGE_UNIT,
        "resolution": str(job.get("resolution") or "").strip().upper(),
        "source": USAGE_SOURCE,
    }
    if any(not value for value in expected.values()) or any(usage.get(k) != v for k, v in expected.items()):
        raise UsageEvidenceConflict("Provider usage does not match the queued generation")
    key = "astrabot:nb3:provider_usage:" + generation_id
    candidate = dict(usage)
    candidate["credits_consumed"] = None if usage.get("credits_consumed") is None else str(usage["credits_consumed"])
    encoded = json.dumps(candidate, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    current = await redis.get(key)
    if current is None:
        inserted = await redis.set(key, encoded, nx=True)
        if inserted:
            return candidate
        current = await redis.get(key)
    existing = _decode(current)
    for field in ("provider", "model", "provider_task_id", "status", "usage_unit", "resolution", "source"):
        if existing.get(field) != candidate.get(field):
            raise UsageEvidenceConflict("Stored usage conflicts on " + field)
    old_credits = existing.get("credits_consumed")
    new_credits = candidate.get("credits_consumed")
    if old_credits is not None and new_credits is not None and Decimal(str(old_credits)) != Decimal(str(new_credits)):
        raise UsageEvidenceConflict("KIE creditsConsumed changed for the same task")
    if old_credits is None and new_credits is not None:
        existing["credits_consumed"] = new_credits
        encoded_update = json.dumps(existing, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        changed = await redis.eval(
            "if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('SET', KEYS[1], ARGV[2]); return 1 end return 0",
            1, key, current, encoded_update,
        )
        if not changed:
            latest = await redis.get(key)
            latest_value = _decode(latest)
            if latest_value.get("credits_consumed") != new_credits:
                raise UsageEvidenceConflict("Concurrent provider usage update conflict")
            existing = latest_value
    return existing


def _fetch_ledger_evidence(connection, job: dict) -> dict:
    if connection is None or not callable(getattr(connection, "cursor", None)):
        raise ValueError("A separate read-only billing ledger connection is required")
    charge_ref = str(job.get("charge_ref_id") or "").strip()
    if not charge_ref:
        raise ValueError("Original charge reference is required")
    if job.get("provider") != "nano_banana_3" or job.get("model") != MODEL:
        raise ValueError("Nano Banana 3 submission metadata is required")
    if str(job.get("charge_reason") or CHARGE_REASON) != CHARGE_REASON:
        raise ValueError("Nano Banana 3 charge reason mismatch")
    fingerprint = str(job.get("charge_fingerprint") or "").strip()
    if not fingerprint:
        raise ValueError("Charge fingerprint is required")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """SELECT ref_id, reason, delta_tokens, meta, created_at
                     FROM public.bot_balance_ledger
                    WHERE ref_id::text = %s OR meta->>'ref_tag' = %s
                    ORDER BY created_at DESC LIMIT 2""",
                (charge_ref, charge_ref),
            )
            rows = cursor.fetchall()
    if len(rows) != 1:
        raise ValueError("Original Nano Banana 3 debit is missing or ambiguous")
    ref_id, actual_reason, delta_tokens, meta, created_at = rows[0]
    if str(actual_reason or "").strip() != CHARGE_REASON:
        raise ValueError("Original ledger reason does not match Nano Banana 3")
    if isinstance(delta_tokens, bool) or not isinstance(delta_tokens, (int, float, Decimal)) or delta_tokens >= 0:
        raise ValueError("Original ledger row is not a debit")
    if Decimal(str(-delta_tokens)) != Decimal(str(int(job.get("charge_tokens") or 0))):
        raise ValueError("Original ledger debit amount does not match submission")
    if not isinstance(meta, dict):
        raise ValueError("Original ledger metadata is invalid")
    if meta.get("provider") != PROVIDER or meta.get("model") != MODEL:
        raise ValueError("Original ledger provider/model metadata does not match")
    if meta.get("request_fingerprint") != fingerprint:
        raise ValueError("Original ledger request fingerprint does not match")
    if meta.get("origin") != "workspace_image":
        raise ValueError("Original ledger origin does not match")
    if created_at is None:
        raise ValueError("Original ledger timestamp is missing")
    return {"ref_id": str(ref_id), "reason": actual_reason, "created_at": created_at}


def ingest_nano_banana_3_analytics(analytics_connection, ledger_connection, *, job: dict, usage: dict) -> dict:
    """Persist verified KIE task and native-credit evidence to analytics staging.

    Requires existing staging migrations 005, 006 and 014. The billing ledger
    connection is read-only and separate from the analytics ingestion connection.
    """
    if analytics_connection is None or not callable(getattr(analytics_connection, "transaction", None)):
        raise ValueError("An analytics transaction connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Billing ledger and analytics connections must be separate")
    if not isinstance(usage, dict) or usage.get("status") != "success":
        raise ValueError("Only confirmed successful provider tasks can be ingested")
    if usage.get("provider") != PROVIDER or usage.get("model") != MODEL:
        raise ValueError("Provider usage model mismatch")
    task_id = str(usage.get("provider_task_id") or "").strip()
    if not task_id:
        raise ValueError("Provider task ID is required")
    if str(job.get("resume_task_id") or "").strip() != task_id:
        raise ValueError("Redis provider task ID does not match submission")
    resolution = str(job.get("resolution") or "").strip().upper()
    if usage.get("resolution") != resolution or resolution not in {"1K", "2K", "4K", "8K"}:
        raise ValueError("Provider usage resolution mismatch")
    ledger = _fetch_ledger_evidence(ledger_connection, job)
    observed_at = usage.get("observed_at")
    if not observed_at:
        raise ValueError("Provider usage observation time is required")
    with analytics_connection.transaction():
        generation_row = analytics_connection.execute(
            """SELECT nabex_analytics.persist_provider_generation_evidence(
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (PROVIDER, MODEL, task_id, str(job["generation_id"]), ledger["ref_id"],
             CHARGE_REASON, ledger["created_at"], "success", observed_at, USAGE_SOURCE),
        ).fetchone()
        if not generation_row or not isinstance(generation_row[0], bool):
            raise RuntimeError("Generation evidence persistence returned an invalid result")
        credits = usage.get("credits_consumed")
        usage_inserted = None
        if credits is not None:
            quantity = Decimal(str(credits))
            if not quantity.is_finite() or quantity < 0:
                raise ValueError("KIE usage credits are invalid")
            usage_row = analytics_connection.execute(
                """SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    %s, %s, %s, %s, %s, %s, %s, %s)""",
                (PROVIDER, MODEL, task_id, quantity, USAGE_UNIT, resolution, observed_at, USAGE_SOURCE),
            ).fetchone()
            if not usage_row or not isinstance(usage_row[0], bool):
                raise RuntimeError("Provider usage persistence returned an invalid result")
            usage_inserted = usage_row[0]
    return {
        "generation_inserted": generation_row[0],
        "usage_inserted": usage_inserted,
        "usage_quantity": None if usage.get("credits_consumed") is None else str(usage["credits_consumed"]),
        "usage_unit": USAGE_UNIT if usage.get("credits_consumed") is not None else None,
        "provider_cost_rub": None,
        "provider_cost_status": "unknown_until_verified_fx_and_credit_price",
    }
