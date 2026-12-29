"""Explicit bridge from provider callbacks to durable analytics evidence.

The caller must supply two distinct connections:
- a read-only ledger connection limited to the required billing columns;
- an analytics-ingestion connection with INSERT-only access to the evidence tables.

This module is deliberately not imported by production workers and does not
create connections, read environment secrets, or enable any live ingestion.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation

from analytics.ledger_lookup import fetch_persisted_ledger_evidence
from analytics.provider_evidence_store import (
    persist_generation_evidence,
    persist_generation_usage_evidence,
)


def ingest_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    provider_task,
    submission,
    *,
    observed_at,
    source,
):
    """Resolve the original token debit, then atomically persist evidence.

    The ledger lookup runs in its own read-only transaction before the
    analytics transaction begins. The evidence row and status event are then
    written together; any persistence error is left to the transaction manager
    to roll back. Replays are idempotent through the store's unique keys.
    """
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if not isinstance(submission, dict):
        raise ValueError("Submission evidence must be a mapping")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    source_ref = submission.get("charge_ref_id")
    expected_reason = submission.get("charge_reason")
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, source_ref, expected_reason
    )

    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )

def ingest_veo31_fast_relax_provider_usage_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    credits_consumed,
    resolution,
    observed_at,
    source="kie_jobs_recordInfo",
):
    """Persist KIE-reported Veo usage after verifying its original token debit.

    The caller supplies the task/usage tuple from the reliable Redis state.
    The original ledger is read-only and independently verifies that the task
    belongs to a Veo 3.1 Fast Relax debit. Native KIE credits are stored as
    credits; this adapter never guesses a USD/RUB exchange rate.
    """
    required = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": internal_job_id,
        "provider_task_id": provider_task_id,
        "model": model,
        "resolution": resolution,
    }
    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Veo 3.1 usage evidence requires {field}")
    if isinstance(credits_consumed, bool) or not isinstance(credits_consumed, int) or credits_consumed < 0:
        raise ValueError("Veo 3.1 KIE credits_consumed must be a nonnegative integer")
    if resolution not in {"720p", "1080p"}:
        raise ValueError("Veo 3.1 usage resolution is unsupported")
    if model not in {"veo3_lite", "veo3_fast", "veo3"}:
        raise ValueError("Veo 3.1 KIE model tier is unsupported")
    if source != "kie_jobs_recordInfo":
        raise ValueError("Veo 3.1 usage source must be KIE task details")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")

    charge_ref = charge_ref_id.strip()
    normalized_model = model.strip()
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, "veo31_fast_relax_video"
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Veo 3.1 ledger metadata is invalid")
    if str(meta.get("origin") or "").strip().casefold() != "workspace_video":
        raise ValueError("Veo 3.1 ledger origin metadata does not match")
    if str(meta.get("provider") or "").strip().casefold() != "veo":
        raise ValueError("Veo 3.1 ledger provider metadata does not match")
    if str(meta.get("model") or "").strip().casefold() != "veo 3.1 fast relax":
        raise ValueError("Veo 3.1 ledger model metadata does not match")
    if str(meta.get("resolution") or "").strip().lower() != resolution:
        raise ValueError("Veo 3.1 ledger resolution does not match usage evidence")

    provider_task = {
        "provider": "kie",
        "model": normalized_model,
        "status": "success",
        "provider_task_id": provider_task_id.strip(),
    }
    submission = {
        "provider": "kie",
        "model": normalized_model,
        "job_id": internal_job_id.strip(),
        "charge_ref_id": charge_ref,
        "charge_reason": "veo31_fast_relax_video",
    }
    with analytics_connection.transaction():
        generation_result = persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )
        usage_result = persist_generation_usage_evidence(
            analytics_connection,
            provider="kie",
            model=normalized_model,
            provider_task_id=provider_task_id.strip(),
            usage_quantity=credits_consumed,
            usage_unit="kie_credit",
            resolution=resolution,
            observed_at=observed_at,
            source=source,
        )
    return {
        "evidence": generation_result["evidence"],
        "status": generation_result["status"],
        "inserted": generation_result["inserted"],
        "usage_evidence": usage_result["usage_evidence"],
        "usage_inserted": usage_result["inserted"],
    }


def ingest_veo31_fast_relax_provider_usage_from_redis_state(
    analytics_connection,
    ledger_connection,
    *,
    job,
    redis_state,
    observed_at,
    source="kie_jobs_recordInfo",
):
    """Dispatch only a completed Veo job with matching durable Redis usage data.

    The caller reads the reliable Redis state using its separately authorized
    Redis connection and passes the resulting mappings here. No Redis or
    billing writes are performed by this ingestion adapter.
    """
    if not isinstance(job, dict) or not isinstance(redis_state, dict):
        raise ValueError("Veo Redis usage ingestion requires job and state mappings")
    phase = str(redis_state.get("phase") or "").strip().lower()
    terminal = str(redis_state.get("terminal") or "").strip().lower()
    if phase not in {"provider_succeeded", "completed"} or terminal not in {"", "completed"}:
        raise ValueError("Veo Redis state is not a confirmed successful provider task")
    usage = redis_state.get("provider_usage")
    if not isinstance(usage, dict):
        raise ValueError("Veo Redis state has no persisted provider usage evidence")
    task_id = str(redis_state.get("task_id") or "").strip()
    usage_task_id = str(usage.get("provider_task_id") or "").strip()
    if not task_id or task_id != usage_task_id:
        raise ValueError("Veo Redis task ID does not match persisted usage evidence")
    charge_ref = str(job.get("charge_ref_id") or redis_state.get("charge_ref_id") or "").strip()
    state_charge_ref = str(redis_state.get("charge_ref_id") or "").strip()
    if not charge_ref or (state_charge_ref and state_charge_ref != charge_ref):
        raise ValueError("Veo Redis charge reference is missing or inconsistent")
    internal_job_id = str(job.get("job_id") or "").strip()
    if not internal_job_id:
        raise ValueError("Veo Redis job ID is required")
    if usage.get("provider") != "kie":
        raise ValueError("Veo Redis usage provider is not KIE")
    if usage.get("unit") != "kie_credit":
        raise ValueError("Veo Redis usage unit is not a KIE credit")
    if usage.get("source") != source:
        raise ValueError("Veo Redis usage source does not match the ingestion source")
    usage_observed_at = str(usage.get("observed_at") or "").strip()
    if not usage_observed_at:
        raise ValueError("Veo Redis usage observation timestamp is missing")

    return ingest_veo31_fast_relax_provider_usage_evidence(
        analytics_connection,
        ledger_connection,
        charge_ref_id=charge_ref,
        internal_job_id=internal_job_id,
        provider_task_id=task_id,
        model=usage.get("model"),
        credits_consumed=usage.get("credits_consumed"),
        resolution=usage.get("resolution"),
        observed_at=usage_observed_at,
        source=source,
    )


def ingest_wan3_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    charge_ref_id,
    *,
    observed_at,
    source="wan3_ledger_task_id",
):
    """Import a Wan 3.0 task mapping already persisted on its original debit.

    This adapter is read-only against the billing ledger. It accepts only the
    exact Wan charge reason and metadata written by the existing worker. Since
    the ledger stores the task ID but not the provider's terminal status, the
    imported status is explicitly "unknown" rather than guessed.
    """
    if not isinstance(charge_ref_id, str) or not charge_ref_id.strip():
        raise ValueError("Wan 3.0 charge_ref_id is required")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref_id.strip(), "wan3_video"
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Wan 3.0 ledger metadata is invalid")
    if str(meta.get("provider") or "").strip().lower() != "kie":
        raise ValueError("Wan 3.0 ledger provider metadata does not match KIE")
    provider_task_id = meta.get("provider_task_id")
    internal_job_id = meta.get("wan3_job_id")
    model = meta.get("model")
    for value, field in (
        (provider_task_id, "provider_task_id"),
        (internal_job_id, "wan3_job_id"),
        (model, "model"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Wan 3.0 ledger metadata requires {field}")

    provider_task = {
        "provider": "kie",
        "model": model.strip(),
        "status": "unknown",
        "provider_task_id": provider_task_id.strip(),
    }
    submission = {
        "provider": "kie",
        "model": model.strip(),
        "job_id": internal_job_id.strip(),
        "charge_ref_id": charge_ref_id.strip(),
        "charge_reason": "wan3_video",
    }
    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )


def ingest_seedance25_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    observed_at,
    source="seedance25_redis_reliable_state",
):
    """Join a Redis-recovered Seedance 2.5 task ID to its original debit.

    The current worker deliberately stores taskId in Redis, not the billing
    ledger. The caller must supply that durable Redis state explicitly. This
    adapter independently verifies the original Seedance debit through the
    read-only ledger connection and never writes to Redis, Supabase, or billing.
    The provider result is marked unknown until a separately verified KIE
    terminal status is supplied.
    """
    required = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": internal_job_id,
        "provider_task_id": provider_task_id,
        "model": model,
    }
    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Seedance 2.5 evidence requires {field}")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    charge_ref = charge_ref_id.strip()
    task_id = provider_task_id.strip()
    job_id = internal_job_id.strip()
    normalized_model = model.strip()
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, "seedance25_video"
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Seedance 2.5 ledger metadata is invalid")
    if str(meta.get("provider_kind") or "").strip().lower() != "seedance25":
        raise ValueError("Seedance 2.5 ledger provider metadata does not match")

    provider_task = {
        "provider": "kie",
        "model": normalized_model,
        "status": "unknown",
        "provider_task_id": task_id,
    }
    submission = {
        "provider": "kie",
        "model": normalized_model,
        "job_id": job_id,
        "charge_ref_id": charge_ref,
        "charge_reason": "seedance25_video",
    }
    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )


def _ingest_kie_redis_task_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    charge_reason,
    provider_model_field,
    provider_model_value,
    observed_at,
    source,
):
    """Join a Redis-recovered KIE task to one verified original token debit."""
    required = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": internal_job_id,
        "provider_task_id": provider_task_id,
        "model": model,
        "charge_reason": charge_reason,
    }
    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"KIE Redis evidence requires {field}")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    charge_ref = charge_ref_id.strip()
    normalized_model = model.strip()
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, charge_reason.strip()
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("KIE ledger metadata is invalid")
    actual_provider_model = str(meta.get(provider_model_field) or "").strip()
    if actual_provider_model.casefold() != provider_model_value.casefold():
        raise ValueError("KIE ledger provider/model metadata does not match")
    ledger_model = str(meta.get("model") or "").strip()
    if ledger_model.casefold() != normalized_model.casefold():
        raise ValueError("KIE ledger model does not match Redis task evidence")

    provider_task = {
        "provider": "kie",
        "model": normalized_model,
        "status": "unknown",
        "provider_task_id": provider_task_id.strip(),
    }
    submission = {
        "provider": "kie",
        "model": normalized_model,
        "job_id": internal_job_id.strip(),
        "charge_ref_id": charge_ref,
        "charge_reason": charge_reason.strip(),
    }
    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )


def ingest_kling3_kie_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    observed_at,
    source="kling3_kie_redis_reliable_state",
):
    """Import a Kling 3.0 KIE task ID recovered from reliable Redis state."""
    return _ingest_kie_redis_task_evidence(
        analytics_connection,
        ledger_connection,
        charge_ref_id=charge_ref_id,
        internal_job_id=internal_job_id,
        provider_task_id=provider_task_id,
        model=model,
        charge_reason="kling3_kie_create",
        provider_model_field="provider",
        provider_model_value="kie",
        observed_at=observed_at,
        source=source,
    )


def ingest_kling3_turbo_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    observed_at,
    source="kling3_turbo_redis_reliable_state",
):
    """Import a Kling 3.0 Turbo task ID recovered from reliable Redis state."""
    return _ingest_kie_redis_task_evidence(
        analytics_connection,
        ledger_connection,
        charge_ref_id=charge_ref_id,
        internal_job_id=internal_job_id,
        provider_task_id=provider_task_id,
        model=model,
        charge_reason="kling3_turbo_create",
        provider_model_field="provider_model",
        provider_model_value="kling-3.0-turbo",
        observed_at=observed_at,
        source=source,
    )


def ingest_sunoapi_workspace_music_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    observed_at,
    provider_backend="sunoapi",
    source="sunoapi_workspace_music_redis_reliable_state",
):
    """Join a recovered SunoAPI task ID to its original workspace_music debit.

    The Redis reliable-state caller supplies the task/job mapping. The adapter
    verifies the original charge reference, exact charge reason, and ledger
    metadata identifying the SunoAPI/Suno workspace route. The ledger does not
    store the selected Suno model, so model is retained as caller-supplied
    submission evidence and is not falsely described as ledger-verified.
    A task ID alone cannot establish a terminal provider result; status remains
    unknown. No billing, Redis, or Supabase writes are performed.
    """
    required = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": internal_job_id,
        "provider_task_id": provider_task_id,
        "model": model,
    }
    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"SunoAPI workspace music evidence requires {field}")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    charge_ref = charge_ref_id.strip()
    normalized_model = model.strip()
    actual_backend = str(provider_backend or "").strip().casefold()
    if actual_backend != "sunoapi":
        raise ValueError("Redis task backend metadata does not match SunoAPI")
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, "workspace_music"
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Workspace music ledger metadata is invalid")
    if str(meta.get("origin") or "").strip().casefold() != "workspace_music":
        raise ValueError("Workspace music ledger origin metadata does not match")
    if str(meta.get("ai") or "").strip().casefold() != "suno":
        raise ValueError("Workspace music ledger AI metadata does not match Suno")
    if str(meta.get("backend") or "").strip().casefold() not in {"auto", "sunoapi"}:
        raise ValueError("Workspace music ledger backend selection does not match Suno/SunoAPI")

    provider_task = {
        "provider": "sunoapi",
        "model": normalized_model,
        "status": "unknown",
        "provider_task_id": provider_task_id.strip(),
    }
    submission = {
        "provider": "sunoapi",
        "model": normalized_model,
        "job_id": internal_job_id.strip(),
        "charge_ref_id": charge_ref,
        "charge_reason": "workspace_music",
    }
    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )


def ingest_piapi_workspace_music_provider_generation_evidence(
    analytics_connection,
    ledger_connection,
    *,
    charge_ref_id,
    internal_job_id,
    provider_task_id,
    model,
    observed_at,
    provider_backend="piapi",
    source="piapi_workspace_music_redis_reliable_state",
):
    """Join a recovered PiAPI music task to its original workspace_music debit.

    The actual backend must come from the reliable Redis task state. The
    original debit metadata may say either "auto" or "piapi", because "auto"
    is charged before provider fallback is resolved. Model and internal job ID
    remain caller-supplied evidence because the ledger does not store them.
    """
    required = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": internal_job_id,
        "provider_task_id": provider_task_id,
        "model": model,
    }
    for field, value in required.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"PiAPI workspace music evidence requires {field}")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")
    if str(provider_backend or "").strip().casefold() != "piapi":
        raise ValueError("Redis task backend metadata does not match PiAPI")

    charge_ref = charge_ref_id.strip()
    normalized_model = model.strip()
    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, "workspace_music"
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Workspace music ledger metadata is invalid")
    if str(meta.get("origin") or "").strip().casefold() != "workspace_music":
        raise ValueError("Workspace music ledger origin metadata does not match")
    if str(meta.get("ai") or "").strip().casefold() != "suno":
        raise ValueError("Workspace music ledger AI metadata does not match Suno")
    if str(meta.get("backend") or "").strip().casefold() not in {"auto", "piapi"}:
        raise ValueError("Workspace music ledger backend selection does not match Suno/PiAPI")

    provider_task = {
        "provider": "piapi",
        "model": normalized_model,
        "status": "unknown",
        "provider_task_id": provider_task_id.strip(),
    }
    submission = {
        "provider": "piapi",
        "model": normalized_model,
        "job_id": internal_job_id.strip(),
        "charge_ref_id": charge_ref,
        "charge_reason": "workspace_music",
    }
    with analytics_connection.transaction():
        return persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source=source,
        )


def ingest_workspace_music_redis_state(
    analytics_connection,
    ledger_connection,
    *,
    job,
    redis_state,
    model,
    observed_at,
    source="workspace_music_reliable_redis_state",
):
    """Dispatch one durable workspace-music Redis snapshot to its provider adapter.

    This is an explicit reconciliation entry point. The caller must obtain the
    job payload and reliable-state snapshot from Redis using a separately
    authorized read-only Redis client, and supply dedicated ledger and analytics
    connections. This function performs no Redis reads and is not wired into
    production workers.
    """
    if not isinstance(job, dict) or not isinstance(redis_state, dict):
        raise ValueError("Workspace music job and Redis state mappings are required")
    job_id = str(job.get("job_id") or "").strip()
    generation_id = str(job.get("generation_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    task_id = str(redis_state.get("task_id") or "").strip()
    backend = str(redis_state.get("backend") or "").strip().casefold()
    phase = str(redis_state.get("phase") or "").strip().casefold()
    ai = str((job.get("payload") or {}).get("ai") or "").strip().casefold()
    if not job_id or not generation_id or not charge_ref_id:
        raise ValueError("Workspace music job identity is incomplete")
    if not task_id:
        raise ValueError("Workspace music Redis state has no provider task ID")
    if phase != "provider_running":
        raise ValueError("Workspace music Redis state is not a confirmed provider submission")
    if ai != "suno":
        raise ValueError("Workspace music job AI selection does not match Suno")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Workspace music model evidence is required")

    common = {
        "charge_ref_id": charge_ref_id,
        "internal_job_id": job_id,
        "provider_task_id": task_id,
        "model": model.strip(),
        "observed_at": observed_at,
        "source": source,
    }
    if backend == "sunoapi":
        return ingest_sunoapi_workspace_music_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            **common,
            provider_backend=backend,
        )
    if backend == "piapi":
        return ingest_piapi_workspace_music_provider_generation_evidence(
            analytics_connection,
            ledger_connection,
            **common,
            provider_backend=backend,
        )
    raise ValueError("Workspace music Redis backend is unsupported for evidence ingestion")




def _require_aware_timestamp(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp")
    return value.strip()


def ingest_nano_banana_3_provider_usage_evidence(
    analytics_connection,
    ledger_connection,
    *,
    job,
    usage,
    observed_at,
):
    """Persist KIE-reported Nano Banana 3 usage against the original debit.

    This is an explicitly invoked staging reconciliation adapter. It reads the
    billing ledger in a separate read-only transaction and writes only through
    the existing append-only analytics functions from migrations 005/006/014.
    It never opens connections, touches Supabase, or converts KIE credits to RUB.
    """
    if not isinstance(job, dict) or not isinstance(usage, dict):
        raise ValueError("Nano Banana 3 job and usage snapshots must be mappings")
    if analytics_connection is None or not callable(
        getattr(analytics_connection, "transaction", None)
    ):
        raise ValueError("An analytics transaction connection is required")
    if ledger_connection is None or not callable(
        getattr(ledger_connection, "cursor", None)
    ):
        raise ValueError("A separate read-only ledger connection is required")
    if analytics_connection is ledger_connection:
        raise ValueError("Ledger and analytics connections must be separate")
    observed_at = _require_aware_timestamp(observed_at, "observed_at")

    generation_id = str(job.get("generation_id") or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    charge_ref = str(job.get("charge_ref_id") or "").strip()
    charge_reason = str(job.get("charge_reason") or "").strip()
    charge_fingerprint = str(job.get("charge_fingerprint") or "").strip()
    model = str(job.get("model") or "").strip()
    resolution = str(job.get("resolution") or "").strip().upper()
    if (
        not generation_id or job_id != generation_id
        or job.get("provider") != "nano_banana_3"
        or job.get("kind") != "workspace_image_run"
        or model != "nano-banana-3"
        or charge_reason != "nano_banana_3"
        or not charge_ref or not charge_fingerprint
        or resolution not in {"1K", "2K", "4K", "8K"}
        or isinstance(job.get("billing_user_id"), bool)
        or not isinstance(job.get("billing_user_id"), int)
        or job.get("billing_user_id") <= 0
    ):
        raise ValueError("Nano Banana 3 submission identity is incomplete or inconsistent")

    task_id = str(usage.get("provider_task_id") or "").strip()
    if (
        usage.get("provider") != "kie"
        or usage.get("model") != model
        or usage.get("status") != "success"
        or usage.get("usage_unit") != "kie_credit"
        or usage.get("resolution") != resolution
        or usage.get("source") != "kie_jobs_recordInfo"
        or not task_id
    ):
        raise ValueError("Nano Banana 3 provider usage evidence is incomplete or inconsistent")
    usage_observed_at = _require_aware_timestamp(
        usage.get("observed_at"), "provider usage observed_at"
    )

    raw_credits = usage.get("credits_consumed")
    credits = None
    if raw_credits is not None:
        if isinstance(raw_credits, bool):
            raise ValueError("KIE credits_consumed must be finite and nonnegative")
        try:
            credits = Decimal(str(raw_credits))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("KIE credits_consumed must be finite and nonnegative") from None
        if not credits.is_finite() or credits < 0:
            raise ValueError("KIE credits_consumed must be finite and nonnegative")
        try:
            exact_database_quantity = credits.quantize(Decimal("0.000001"))
        except InvalidOperation:
            raise ValueError("KIE credits_consumed exceeds analytics numeric precision") from None
        if exact_database_quantity != credits or credits >= Decimal("1000000000000"):
            raise ValueError("KIE credits_consumed exceeds analytics numeric precision")

    expected_tokens = job.get("charge_tokens")
    if (
        isinstance(expected_tokens, bool)
        or not isinstance(expected_tokens, int)
        or expected_tokens <= 0
    ):
        raise ValueError("Nano Banana 3 original token debit amount is invalid")

    ledger_row = fetch_persisted_ledger_evidence(
        ledger_connection, charge_ref, charge_reason,
        expected_user_id=job["billing_user_id"],
    )
    meta = ledger_row.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Nano Banana 3 billing metadata is invalid")
    expected_meta = {
        "provider": "kie",
        "model": model,
        "origin": "workspace_image",
        "resolution": resolution,
        "request_fingerprint": charge_fingerprint,
    }
    for field, expected in expected_meta.items():
        actual = meta.get(field)
        if str(actual or "").strip() != expected:
            raise ValueError(f"Nano Banana 3 ledger {field} metadata does not match")
    delta = ledger_row.get("delta_tokens")
    if (
        isinstance(delta, bool)
        or not isinstance(delta, (int, float, Decimal))
        or Decimal(str(-delta)) != Decimal(expected_tokens)
    ):
        raise ValueError("Nano Banana 3 ledger debit amount does not match submission")

    provider_task = {
        "provider": "kie",
        "model": model,
        "status": "success",
        "provider_task_id": task_id,
    }
    submission = {
        "provider": "kie",
        "model": model,
        "job_id": generation_id,
        "charge_ref_id": charge_ref,
        "charge_reason": charge_reason,
    }
    with analytics_connection.transaction():
        generation_result = persist_generation_evidence(
            analytics_connection,
            provider_task,
            submission,
            ledger_row=ledger_row,
            observed_at=observed_at,
            source="kie_jobs_recordInfo",
        )
        usage_result = None
        if credits is not None:
            usage_result = persist_generation_usage_evidence(
                analytics_connection,
                provider="kie",
                model=model,
                provider_task_id=task_id,
                usage_quantity=credits,
                usage_unit="kie_credit",
                resolution=resolution,
                observed_at=usage_observed_at,
                source="kie_jobs_recordInfo",
            )
    return {
        "evidence": generation_result["evidence"],
        "status": generation_result["status"],
        "inserted": generation_result["inserted"],
        "usage_evidence": None if usage_result is None else usage_result["usage_evidence"],
        "usage_inserted": None if usage_result is None else usage_result["inserted"],
        "usage_quantity": None if credits is None else str(credits),
        "usage_unit": None if credits is None else "kie_credit",
        "provider_cost_rub": None,
        "provider_cost_status": "unknown_until_verified_fx_and_credit_price",
    }


def ingest_nano_banana_3_provider_usage_from_redis_state(
    analytics_connection,
    ledger_connection,
    *,
    job,
    redis_state,
    observed_at,
):
    """Dispatch one explicitly supplied NB3 Redis snapshot; no Redis writes."""
    if not isinstance(redis_state, dict):
        raise ValueError("Nano Banana 3 Redis state must be a mapping")
    submission_state = redis_state.get("submission_state")
    usage = redis_state.get("provider_usage")
    if not isinstance(submission_state, str) or not isinstance(usage, dict):
        raise ValueError("Nano Banana 3 Redis state is missing submission or provider usage evidence")
    task_id = str(usage.get("provider_task_id") or "").strip()
    if not task_id:
        raise ValueError("Nano Banana 3 Redis usage task ID is missing")
    if submission_state not in {"terminal", "task:" + task_id}:
        raise ValueError("Nano Banana 3 submission state does not match successful provider usage")
    return ingest_nano_banana_3_provider_usage_evidence(
        analytics_connection,
        ledger_connection,
        job=job,
        usage=usage,
        observed_at=observed_at,
    )
