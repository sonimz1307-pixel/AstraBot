"""Reliable HappyWan queue consumer inside the existing workspace media worker."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from happywan_billing import (
    HAPPYWAN_REFUND_REASON,
    happywan_refund_exists,
    is_happywan_provider_submission_started,
    list_happywan_recovery_charges,
    load_happywan_task_id,
    mark_happywan_refund_pending,
    mark_happywan_refund_reconciled,
    persist_happywan_task_id,
    refund_happywan_once,
)
from happywan_config import (
    HAPPYWAN_CONCURRENCY,
    HAPPYWAN_ORPHAN_GRACE_SEC,
    HAPPYWAN_QUEUE_NAME,
    HAPPYWAN_RELIABLE_STALE_SEC,
    HAPPYWAN_RELIABLE_TOUCH_SEC,
)
from happywan_queue_guard import assert_happywan_queue_isolated
from happywan_transport import RedisHappyWanJournal
from queue_redis import (
    ack_reliable_job,
    dequeue_reliable_job,
    get_redis,
    get_reliable_job_state,
    requeue_reliable_job,
    reliable_job_was_enqueued,
    set_reliable_job_state,
    touch_reliable_job,
)
from wan3_reliable import wan3_release_enqueue_marker

happywan_sem = asyncio.Semaphore(HAPPYWAN_CONCURRENCY)


async def _happywan_persist_task_id_reliably(*, job: Dict[str, Any], task_id: str) -> None:
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    charge_ref = str(job.get("charge_ref_id") or "").strip()
    if not task or not job_id or not charge_ref:
        raise RuntimeError("HappyWan taskId persistence requires task_id, job_id and charge_ref_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        db_saved = False
        redis_saved = False
        try:
            db_saved = await asyncio.to_thread(persist_happywan_task_id, charge_ref, task, job_id)
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/happywan] DB taskId persistence pending job={job_id} attempt={attempt}: {exc}", flush=True)
        try:
            await set_reliable_job_state(
                queue_name=HAPPYWAN_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=HAPPYWAN_QUEUE_NAME, job_id=job_id)
            redis_saved = str((state or {}).get("task_id") or "").strip() == task
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/happywan] Redis taskId persistence pending job={job_id} attempt={attempt}: {exc}", flush=True)
        if db_saved and redis_saved:
            return
        if attempt == 1 or attempt % 12 == 0:
            print(f"[workspace_media/happywan] CRITICAL taskId not durable in both stores job={job_id} attempt={attempt}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _happywan_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(HAPPYWAN_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"HappyWan reliable lease lost for job={job.get('job_id')}")


async def _happywan_quarantine_unknown_submission(job: Dict[str, Any]) -> None:
    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("HappyWan manual-review quarantine requires job_id")
    await set_reliable_job_state(
        queue_name=HAPPYWAN_QUEUE_NAME,
        job_id=job_id,
        updates={
            "terminal": "manual_review",
            "phase": "manual_review",
            "manual_review_reason": "provider_submission_outcome_unknown_without_task_id",
        },
        ttl_sec=30 * 24 * 3600,
    )
    print(f"[workspace_media/happywan] submission outcome unknown; quarantined job={job_id}", flush=True)
    await ack_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job)


_HAPPYWAN_RECOVERY_LOCK_KEY = "nabex:happywan:recovery:reconciler_lock"
_HAPPYWAN_RECOVERY_LOCK_TTL_SEC = 600
_HAPPYWAN_RECOVERY_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


async def _happywan_reconcile_charge_row(
    row: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    grace_sec: int = HAPPYWAN_ORPHAN_GRACE_SEC,
) -> str:
    """Refund only a proven orphan charge that never crossed the KIE boundary."""
    if not isinstance(row, dict):
        return "skip"
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    if meta.get("happywan_recovery_open") is not True:
        return "skip"

    ref_id = str(row.get("ref_id") or "").strip()
    job_id = str(meta.get("happywan_job_id") or "").strip()
    queue_name = str(meta.get("happywan_queue_name") or HAPPYWAN_QUEUE_NAME).strip()
    if not ref_id or not job_id or queue_name != HAPPYWAN_QUEUE_NAME:
        return "missing_identity"

    try:
        if await asyncio.to_thread(happywan_refund_exists, ref_id):
            await asyncio.to_thread(
                mark_happywan_refund_reconciled, ref_id,
                stage="recovery_existing_refund",
            )
            return "already_refunded"
    except Exception:
        return "refund_lookup_unknown"

    try:
        task_id = await asyncio.to_thread(load_happywan_task_id, ref_id)
    except Exception:
        task_id = ""
    if task_id:
        try:
            await asyncio.to_thread(persist_happywan_task_id, ref_id, task_id, job_id)
        except Exception:
            pass
        return "task_id_found"

    try:
        state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
    except Exception:
        state = None
    state = state if isinstance(state, dict) else {}
    state_task_id = str(state.get("task_id") or "").strip()
    if state_task_id:
        try:
            saved = await asyncio.to_thread(persist_happywan_task_id, ref_id, state_task_id, job_id)
            return "task_id_restored" if saved else "task_id_restore_pending"
        except Exception:
            return "task_id_restore_pending"

    terminal = str(state.get("terminal") or "").strip().lower()
    if terminal in {"manual_review", "completed"}:
        return "terminal_requires_review"

    try:
        enqueued = await reliable_job_was_enqueued(queue_name=queue_name, job_id=job_id)
    except Exception:
        enqueued = None
    if enqueued is not False:
        return "queued_or_unknown"

    try:
        provider_started = await asyncio.to_thread(is_happywan_provider_submission_started, ref_id)
    except Exception:
        provider_started = True
    if provider_started:
        return "provider_submission_unknown"

    created_raw = row.get("created_at")
    try:
        if isinstance(created_raw, datetime):
            created = created_raw
        else:
            created = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        check_now = now or datetime.now(timezone.utc)
        if check_now.tzinfo is None:
            check_now = check_now.replace(tzinfo=timezone.utc)
        age_seconds = (check_now - created).total_seconds()
    except Exception:
        return "created_at_unknown"
    if age_seconds < max(0, int(grace_sec)):
        return "grace_period"

    try:
        user_id = int(row.get("telegram_user_id") or 0)
        delta = int(row.get("delta_tokens") or 0)
        amount = abs(delta)
    except Exception:
        return "charge_row_invalid"
    fingerprint = str(meta.get("request_fingerprint") or "")
    model = str(meta.get("model") or "")
    resolution = str(meta.get("resolution") or "")
    origin = str(meta.get("origin") or "")
    if (
        user_id <= 0 or delta >= 0 or amount <= 0
        or len(fingerprint) != 64 or any(ch not in "0123456789abcdef" for ch in fingerprint)
        or model not in {"happywan/video", "happywan/video-prime"}
        or resolution not in {"480P", "720P", "1080P"}
        or origin not in {"workspace_video", "telegram_video"}
    ):
        return "charge_metadata_invalid"

    charge = {
        "user_id": user_id,
        "amount": amount,
        "ref_id": ref_id,
        "fingerprint": fingerprint,
        "model": model,
        "resolution": resolution,
        "origin": origin,
    }
    try:
        await asyncio.to_thread(
            refund_happywan_once,
            charge,
            meta={
                "origin": origin,
                "stage": "orphan_enqueue_missing",
                "job_id": job_id,
                "queue_name": queue_name,
                "reconciler": "happywan_worker",
            },
        )
        refunded = await asyncio.to_thread(happywan_refund_exists, ref_id)
        if refunded:
            await asyncio.to_thread(
                mark_happywan_refund_reconciled, ref_id,
                stage="orphan_enqueue_missing",
            )
            return "refunded"
        raise RuntimeError("HappyWan refund ledger row was not confirmed")
    except Exception as exc:
        try:
            await asyncio.to_thread(
                mark_happywan_refund_pending,
                ref_id,
                job_id=job_id,
                queue_name=queue_name,
                tokens=amount,
                stage="orphan_reconciler_refund_failed",
                error=str(exc),
            )
        except Exception:
            pass
        return "refund_pending"


async def _happywan_reconcile_open_charges_once() -> None:
    redis = await get_redis(HAPPYWAN_QUEUE_NAME)
    lock_token = uuid4().hex
    acquired = await redis.set(
        _HAPPYWAN_RECOVERY_LOCK_KEY,
        lock_token,
        nx=True,
        ex=_HAPPYWAN_RECOVERY_LOCK_TTL_SEC,
    )
    if not acquired:
        return
    try:
        rows = await asyncio.to_thread(list_happywan_recovery_charges, batch_size=250)
        for row in rows:
            try:
                status = await _happywan_reconcile_charge_row(row)
                if status not in {"skip", "grace_period", "queued_or_unknown", "provider_submission_unknown"}:
                    print(
                        f"[workspace_media/happywan] recovery ref={row.get('ref_id')} status={status}",
                        flush=True,
                    )
            except Exception as exc:
                print(
                    f"[workspace_media/happywan] recovery row failed ref={row.get('ref_id')}: {exc}",
                    flush=True,
                )
    finally:
        try:
            await redis.eval(_HAPPYWAN_RECOVERY_RELEASE_LUA, 1, _HAPPYWAN_RECOVERY_LOCK_KEY, lock_token)
        except Exception:
            pass


async def _happywan_recovery_loop() -> None:
    while True:
        try:
            await _happywan_reconcile_open_charges_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[workspace_media/happywan] recovery loop error: {exc}", flush=True)
        await asyncio.sleep(60)


async def _happywan_worker_slot(slot: int, intake=None) -> None:
    from functools import partial
    from worker_intake import WorkerIntake

    controlled = intake is not None
    intake = intake if controlled else WorkerIntake()
    read_job = partial(intake.reliable, dequeue_reliable_job) if controlled else dequeue_reliable_job
    from app.services.workspace_worker_jobs import (
        process_tg_happywan_video_job,
        process_workspace_video_job,
    )

    consumer = f"workspace_media:happywan:{os.getpid()}:{slot}"
    print(f"[workspace_media] happywan reliable slot={slot} queue={HAPPYWAN_QUEUE_NAME}", flush=True)
    async for _ in intake.cycles("redis:happywan"):
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await read_job(
                queue_name=HAPPYWAN_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=HAPPYWAN_RELIABLE_STALE_SEC,
            )
            if not job:
                continue

            job_id = str(job.get("job_id") or "").strip()
            charge_ref = str(job.get("charge_ref_id") or "").strip()
            state = await get_reliable_job_state(queue_name=HAPPYWAN_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal == "manual_review":
                await ack_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job)
                job = None
                continue
            if terminal in {"completed", "failed"}:
                acked = await ack_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job)
                if acked and job_id:
                    try:
                        await wan3_release_enqueue_marker(queue_name=HAPPYWAN_QUEUE_NAME, job_id=job_id)
                    except Exception:
                        pass
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
            provider_rejection = ""
            if not resume_task_id and charge_ref:
                resume_task_id = await asyncio.to_thread(load_happywan_task_id, charge_ref)
            if not resume_task_id and job_id:
                journal = RedisHappyWanJournal(await get_redis(HAPPYWAN_QUEUE_NAME))
                resume_task_id = await journal.get_task_id(job_id)
                if not resume_task_id:
                    provider_rejection = await journal.get_rejection_code(job_id)
            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id
                job["initial_submission"] = False
                await set_reliable_job_state(
                    queue_name=HAPPYWAN_QUEUE_NAME,
                    job_id=job_id,
                    updates={"task_id": resume_task_id, "phase": "provider_running"},
                    ttl_sec=30 * 24 * 3600,
                )
            else:
                marker_started = await asyncio.to_thread(is_happywan_provider_submission_started, charge_ref) if charge_ref else True
                phase = str((state or {}).get("phase") or "").strip().lower()
                if marker_started and phase == "provider_submission_started" and not provider_rejection:
                    await _happywan_quarantine_unknown_submission(job)
                    job = None
                    continue
                job["initial_submission"] = not marker_started
                if not phase:
                    await set_reliable_job_state(
                        queue_name=HAPPYWAN_QUEUE_NAME,
                        job_id=job_id,
                        updates={"phase": "provider_submission_started", "charge_ref_id": charge_ref},
                        ttl_sec=30 * 24 * 3600,
                    )

            async def _persist_task_id(task_id: str) -> None:
                await _happywan_persist_task_id_reliably(job=job, task_id=task_id)

            async def _run_job() -> bool:
                async with happywan_sem:
                    kind = str(job.get("kind") or "").strip().lower()
                    if kind == "tg_happywan_video_run":
                        return bool(await process_tg_happywan_video_job(job, on_provider_task_id=_persist_task_id))
                    if kind == "workspace_video_run":
                        return bool(await process_workspace_video_job(job, on_provider_task_id=_persist_task_id))
                    raise RuntimeError(f"Unsupported HappyWan reliable job kind: {kind}")

            heartbeat = asyncio.create_task(_happywan_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait({handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/happywan] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None

            await set_reliable_job_state(
                queue_name=HAPPYWAN_QUEUE_NAME,
                job_id=job_id,
                updates={
                    "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                    "terminal": "completed" if ok else "failed",
                    "phase": "completed" if ok else "failed",
                },
                ttl_sec=30 * 24 * 3600,
            )
            acked = await ack_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job)
            if acked and job_id:
                try:
                    await wan3_release_enqueue_marker(queue_name=HAPPYWAN_QUEUE_NAME, job_id=job_id)
                except Exception:
                    pass
            print(f"[workspace_media/happywan] {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=HAPPYWAN_QUEUE_NAME, job=job))
                except Exception as exc:
                    print(f"[workspace_media/happywan] FAILED to requeue shutdown job: {exc}", flush=True)
            raise
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
            print(f"[workspace_media/happywan] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)


async def run_happywan_worker(*, enable_recovery: bool = True, intake=None) -> None:
    """Start the HappyWan consumer; recovery can be disabled for an empty staging smoke test."""
    assert_happywan_queue_isolated(HAPPYWAN_QUEUE_NAME)
    for slot in range(1, HAPPYWAN_CONCURRENCY + 1):
        asyncio.create_task(_happywan_worker_slot(slot, intake))
    if enable_recovery:
        asyncio.create_task(_happywan_recovery_loop())
    else:
        print(
            "[workspace_media/happywan] recovery loop disabled for isolated staging smoke test",
            flush=True,
        )
    while True:
        await asyncio.sleep(3600)
