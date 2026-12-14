"""Reliable HappyWan queue consumer inside the existing workspace media worker."""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Optional

from happywan_billing import (
    is_happywan_provider_submission_started,
    load_happywan_task_id,
    persist_happywan_task_id,
)
from happywan_config import (
    HAPPYWAN_CONCURRENCY,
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


async def _happywan_worker_slot(slot: int) -> None:
    from app.services.workspace_worker_jobs import (
        process_tg_happywan_video_job,
        process_workspace_video_job,
    )

    consumer = f"workspace_media:happywan:{os.getpid()}:{slot}"
    print(f"[workspace_media] happywan reliable slot={slot} queue={HAPPYWAN_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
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
            if not resume_task_id and charge_ref:
                resume_task_id = await asyncio.to_thread(load_happywan_task_id, charge_ref)
            if not resume_task_id and job_id:
                try:
                    journal = RedisHappyWanJournal(await get_redis())
                    resume_task_id = await journal.get_task_id(job_id)
                except Exception:
                    resume_task_id = ""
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
                if marker_started and phase == "provider_submission_started":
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


async def run_happywan_worker() -> None:
    assert_happywan_queue_isolated(HAPPYWAN_QUEUE_NAME)
    for slot in range(1, HAPPYWAN_CONCURRENCY + 1):
        asyncio.create_task(_happywan_worker_slot(slot))
    while True:
        await asyncio.sleep(3600)
