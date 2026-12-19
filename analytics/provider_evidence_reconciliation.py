"""Allowlisted, read-only reconciliation dispatcher for durable provider snapshots.

The caller supplies snapshots fetched with separately authorized read-only Redis
and billing clients. This module performs no Redis reads, provider API calls,
connection creation, or production-worker wiring.
"""
import json
import os
import re

from analytics.provider_evidence_batch import async_reconcile_provider_evidence_batch
from analytics.provider_evidence_pipeline import (
    ingest_kling3_kie_provider_generation_evidence,
    ingest_kling3_turbo_provider_generation_evidence,
    ingest_nano_banana_3_provider_usage_from_redis_state,
    ingest_seedance25_provider_generation_evidence,
    ingest_veo31_fast_relax_provider_usage_from_redis_state,
    ingest_wan3_provider_generation_evidence,
    ingest_workspace_music_redis_state,
)

_SUPPORTED_ROUTES = {
    "seedance25",
    "kling3_kie",
    "kling3_turbo",
    "workspace_music",
    "wan3",
    "veo31_fast_relax",
    "nano_banana_3",
}


def ingest_provider_snapshot(
    analytics_connection,
    ledger_connection,
    *,
    route,
    job,
    redis_state=None,
    model=None,
    observed_at,
):
    """Import one explicitly supplied durable snapshot into isolated analytics.

    A snapshot is evidence only when its job and Redis state agree on the
    identifiers required by the route. Provider status remains unknown unless
    independently verified by a provider-status source. The adapters perform
    the exact original-debit lookup and idempotent append-only persistence.
    """
    normalized_route = str(route or "").strip().lower()
    if normalized_route not in _SUPPORTED_ROUTES:
        raise ValueError("Unsupported provider evidence route")
    if not isinstance(job, dict):
        raise ValueError("Provider job snapshot must be a mapping")
    if not isinstance(observed_at, str) or not observed_at.strip():
        raise ValueError("observed_at is required")

    job_id = str(job.get("job_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()

    if normalized_route == "nano_banana_3":
        return ingest_nano_banana_3_provider_usage_from_redis_state(
            analytics_connection,
            ledger_connection,
            job=job,
            redis_state=redis_state,
            observed_at=observed_at,
        )

    if normalized_route == "veo31_fast_relax":
        return ingest_veo31_fast_relax_provider_usage_from_redis_state(
            analytics_connection,
            ledger_connection,
            job=job,
            redis_state=redis_state,
            observed_at=observed_at,
        )

    if normalized_route == "wan3":
        if not charge_ref_id:
            raise ValueError("Provider job snapshot requires charge_ref_id")
        # Wan 3.0 stores its task mapping on the original ledger debit.
        return ingest_wan3_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            charge_ref_id,
            observed_at=observed_at,
            source="wan3_ledger_task_mapping",
        )

    if not job_id or not charge_ref_id:
        raise ValueError("Provider job snapshot requires job_id and charge_ref_id")
    if not isinstance(redis_state, dict):
        raise ValueError("A Redis reliable-state snapshot is required")
    task_id = str(redis_state.get("task_id") or "").strip()
    phase = str(redis_state.get("phase") or "").strip().lower()
    if not task_id or phase != "provider_running":
        raise ValueError("Redis snapshot does not prove a durable provider task submission")

    resolved_model = str(model or redis_state.get("model") or "").strip()
    if not resolved_model:
        raise ValueError("Provider model evidence is required")

    if normalized_route == "seedance25":
        return ingest_seedance25_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            charge_ref_id=charge_ref_id,
            internal_job_id=job_id,
            provider_task_id=task_id,
            model=resolved_model,
            observed_at=observed_at,
        )

    if normalized_route == "kling3_kie":
        return ingest_kling3_kie_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            charge_ref_id=charge_ref_id,
            internal_job_id=job_id,
            provider_task_id=task_id,
            model=resolved_model,
            observed_at=observed_at,
        )

    if normalized_route == "kling3_turbo":
        return ingest_kling3_turbo_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            charge_ref_id=charge_ref_id,
            internal_job_id=job_id,
            provider_task_id=task_id,
            model=resolved_model,
            observed_at=observed_at,
        )

    # Workspace music additionally requires the stable generation ID used
    # by its existing ledger/evidence adapter.
    generation_id = str(job.get("generation_id") or "").strip()
    if not generation_id:
        raise ValueError("Workspace music job snapshot requires generation_id")

    # The backend is authoritative only when read from reliable Redis state;
    # the job payload independently confirms the selected Suno AI route.
    return ingest_workspace_music_redis_state(
        analytics_connection,
        ledger_connection,
        job=job,
        redis_state=redis_state,
        model=resolved_model,
        observed_at=observed_at,
    )


def _redis_key_component(value, field, *, max_length):
    """Validate one untrusted component before composing an exact Redis key."""
    if (not isinstance(value, str) or not value
            or len(value) > max_length
            or re.fullmatch(r"[A-Za-z0-9_.-]+", value) is None):
        raise ValueError(f"{field} must be a single safe Redis key component")
    return value


async def ingest_provider_snapshot_from_redis(
    analytics_connection,
    ledger_connection,
    redis_connection,
    *,
    route,
    queue_name,
    job,
    model=None,
    observed_at,
):
    """Read route-specific reliable-state keys and reconcile without Redis writes.

    The Redis connection is injected by the caller and is used only for GET.
    Existing routes read one state key; Nano Banana 3 reads its two exact
    submission/usage keys. No scans, queue mutations, deletions or connection
    creation occur. Wan 3.0 remains ledger-mapped without Redis.
    """
    normalized_route = str(route or "").strip().lower()
    if normalized_route not in _SUPPORTED_ROUTES:
        raise ValueError("Unsupported provider evidence route")
    if normalized_route == "wan3":
        return ingest_provider_snapshot(
            analytics_connection,
            ledger_connection,
            route=normalized_route,
            job=job,
            redis_state=None,
            model=model,
            observed_at=observed_at,
        )

    if redis_connection is None or not callable(getattr(redis_connection, "get", None)):
        raise ValueError("A read-only Redis connection is required")
    if not isinstance(queue_name, str) or not queue_name.strip():
        raise ValueError("queue_name is required")
    queue_name = _redis_key_component(queue_name.strip(), "queue_name", max_length=128)
    if not isinstance(job, dict):
        raise ValueError("Provider job snapshot must be a mapping")
    job_id = _redis_key_component(str(job.get("job_id") or "").strip(), "job_id", max_length=256)

    if normalized_route == "nano_banana_3":
        if queue_name.strip() != "workspace_nano_banana3":
            raise ValueError("Nano Banana 3 queue name does not match its isolated queue")
        generation_id = _redis_key_component(
            str(job.get("generation_id") or "").strip(), "generation_id", max_length=256
        )
        if generation_id != job_id:
            raise ValueError("Nano Banana 3 job and generation IDs do not match")
        submission_key = "astrabot:nb3:submission:" + generation_id
        usage_key = "astrabot:nb3:provider_usage:" + generation_id
        raw_submission_state = await redis_connection.get(submission_key)
        raw_usage = await redis_connection.get(usage_key)
        if raw_submission_state is None:
            raise ValueError("No Nano Banana 3 submission state exists in Redis")
        if raw_usage is None:
            raise ValueError("No Nano Banana 3 provider usage evidence exists in Redis")
        if isinstance(raw_submission_state, bytes):
            raw_submission_state = raw_submission_state.decode("utf-8")
        if not isinstance(raw_submission_state, str):
            raise ValueError("Nano Banana 3 submission state must be text")
        if isinstance(raw_usage, bytes):
            raw_usage = raw_usage.decode("utf-8")
        if not isinstance(raw_usage, str):
            raise ValueError("Nano Banana 3 provider usage state must be JSON text")
        try:
            provider_usage = json.loads(raw_usage)
        except (TypeError, ValueError) as exc:
            raise ValueError("Nano Banana 3 provider usage state contains invalid JSON") from exc
        if not isinstance(provider_usage, dict):
            raise ValueError("Nano Banana 3 provider usage state must be a JSON object")
        return ingest_provider_snapshot(
            analytics_connection,
            ledger_connection,
            route=normalized_route,
            job=job,
            redis_state={
                "submission_state": raw_submission_state,
                "provider_usage": provider_usage,
            },
            model=model,
            observed_at=observed_at,
        )

    # Keep this key format aligned with queue_redis._reliable_state_key.
    # Build it locally so the analytics package does not import the worker's
    # Redis client dependency; issue one exact GET only.
    state_prefix = (
        os.getenv("REDIS_RELIABLE_STATE_PREFIX", "astrabot:jobstate")
        or "astrabot:jobstate"
    ).strip().rstrip(":") or "astrabot:jobstate"
    state_key = f"{state_prefix}:{queue_name.strip()}:{job_id}"
    raw = await redis_connection.get(state_key)
    if raw is None:
        raise ValueError("No reliable Redis state exists for this provider job")
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str):
        raise ValueError("Reliable Redis state must be JSON text")
    try:
        redis_state = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Reliable Redis state contains invalid JSON") from exc
    if not isinstance(redis_state, dict):
        raise ValueError("Reliable Redis state must contain a JSON object")

    return ingest_provider_snapshot(
        analytics_connection,
        ledger_connection,
        route=normalized_route,
        job=job,
        redis_state=redis_state,
        model=model,
        observed_at=observed_at,
    )


async def ingest_provider_snapshots_batch_from_redis(
    analytics_connection,
    ledger_connection,
    redis_connection,
    snapshots,
    *,
    max_items=100,
    max_attempts=3,
):
    """Run bounded read-only Redis collection and evidence ingestion.

    Each snapshot must explicitly contain route, queue_name, job, observed_at,
    and optionally model. All clients/connections are injected by the caller.
    This function does not discover jobs, scan queues, schedule itself, or
    create/close connections. Only transient transport errors are retried.
    """
    async def ingest_one(snapshot):
        if not isinstance(snapshot, dict):
            raise ValueError("Provider batch snapshot must be an object")
        required = ("route", "queue_name", "job", "observed_at")
        missing = [key for key in required if key not in snapshot]
        if missing:
            raise ValueError("Provider batch snapshot is missing required fields")
        return await ingest_provider_snapshot_from_redis(
            analytics_connection,
            ledger_connection,
            redis_connection,
            route=snapshot["route"],
            queue_name=snapshot["queue_name"],
            job=snapshot["job"],
            model=snapshot.get("model"),
            observed_at=snapshot["observed_at"],
        )

    return await async_reconcile_provider_evidence_batch(
        snapshots,
        ingest_one,
        max_items=max_items,
        max_attempts=max_attempts,
        retryable_exceptions=(TimeoutError, ConnectionError),
    )
