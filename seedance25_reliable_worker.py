"""Reliable Redis-Streams consumer for Workspace Seedance 2.5 jobs."""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Optional

from queue_redis import (
    ack_reliable_job,
    delete_reliable_job_state,
    dequeue_reliable_job,
    get_reliable_job_state,
    requeue_reliable_job,
    set_reliable_job_state,
    touch_reliable_job,
)
from app.services.workspace_worker_jobs import process_workspace_video_job

SEEDANCE25_QUEUE_NAME = (os.getenv("SEEDANCE25_QUEUE_NAME", "seedance25") or "seedance25").strip() or "seedance25"
SEEDANCE25_CONCURRENCY = max(1, int(os.getenv("SEEDANCE25_CONCURRENCY", "1") or "1"))
SEEDANCE25_STALE_SEC = max(120, int(os.getenv("SEEDANCE25_RELIABLE_STALE_SEC", "300") or "300"))
SEEDANCE25_TOUCH_SEC = max(15, int(os.getenv("SEEDANCE25_RELIABLE_TOUCH_SEC", "60") or "60"))
_seedance25_sem = asyncio.Semaphore(SEEDANCE25_CONCURRENCY)


class _LeaseLost(RuntimeError):
    pass


async def _heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(SEEDANCE25_TOUCH_SEC)
        owned = await touch_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
        if owned is not True:
            # False means ownership was lost; None means Redis could not
            # confirm the lease. In either case stop provider polling/submission
            # rather than risk two consumers running the same paid generation.
            raise _LeaseLost(f"Seedance 2.5 reliable lease not confirmed job={job.get('job_id')}")


async def _worker_slot(slot: int, intake=None) -> None:
    from functools import partial
    from worker_intake import WorkerIntake

    controlled = intake is not None
    intake = intake if controlled else WorkerIntake()
    read_job = partial(intake.reliable, dequeue_reliable_job) if controlled else dequeue_reliable_job
    consumer = f"workspace_media:seedance25:{os.getpid()}:{slot}"
    print(f"[workspace_media] seedance25 reliable slot={slot} queue={SEEDANCE25_QUEUE_NAME}", flush=True)
    async for _ in intake.cycles("redis:seedance25"):
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler: Optional[asyncio.Task] = None
        try:
            job = await read_job(
                queue_name=SEEDANCE25_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=SEEDANCE25_STALE_SEC,
            )
            if not job:
                continue
            if str(job.get("kind") or "").strip().lower() != "workspace_video_run" or str(job.get("provider") or "").strip().lower() != "seedance25":
                raise RuntimeError(f"Unexpected job on Seedance 2.5 queue: kind={job.get('kind')} provider={job.get('provider')}")

            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed"}:
                if await ack_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job) and job_id:
                    await delete_reliable_job_state(queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id)
                job = None
                continue

            resume_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
            if resume_id:
                job["resume_task_id"] = resume_id
                job["provider_task_id"] = resume_id

            async def persist_task_id(task_id: str) -> None:
                task = str(task_id or "").strip()
                if not task:
                    raise RuntimeError("Seedance 2.5 returned an empty provider task id")
                if not job_id:
                    raise RuntimeError("Seedance 2.5 reliable job is missing job_id")
                await set_reliable_job_state(
                    queue_name=SEEDANCE25_QUEUE_NAME,
                    job_id=job_id,
                    updates={"task_id": task, "phase": "provider_running"},
                )
                job["resume_task_id"] = task
                job["provider_task_id"] = task

            async def run() -> bool:
                async with _seedance25_sem:
                    return bool(await process_workspace_video_job(job, on_provider_task_id=persist_task_id))

            heartbeat = asyncio.create_task(_heartbeat(job))
            handler = asyncio.create_task(run())
            done, _ = await asyncio.wait({handler, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                exc = heartbeat.exception()
                if exc is not None:
                    if not handler.done():
                        handler.cancel()
                        try:
                            await handler
                        except asyncio.CancelledError:
                            pass
                    if isinstance(exc, _LeaseLost):
                        print(f"[workspace_media] seedance25 lease lost; old consumer stops job={job_id}", flush=True)
                        job = None
                        heartbeat = None
                        handler = None
                        continue
                    raise exc

            ok = bool(await handler)
            handler = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None

            if job_id:
                await set_reliable_job_state(
                    queue_name=SEEDANCE25_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                )
            acked = await ack_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
            if acked and job_id:
                await delete_reliable_job_state(queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id)
            print(f"[workspace_media] seedance25 {'completed' if ok else 'terminal-failed'} job={job_id} acked={acked}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler and not handler.done():
                handler.cancel()
                try:
                    await handler
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job))
                except Exception as exc:
                    print(f"[workspace_media] seedance25 shutdown requeue failed job={job.get('job_id')}: {exc}", flush=True)
            raise
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
            if handler and not handler.done():
                handler.cancel()
            # Leave pending and unacked. The next stale reclaim resumes the saved
            # provider task id, preventing an accidental second paid submission.
            print(f"[workspace_media] seedance25 retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)


async def run_seedance25_worker(*, intake=None) -> None:
    await asyncio.gather(*[
        _worker_slot(slot, intake) for slot in range(1, SEEDANCE25_CONCURRENCY + 1)
    ])
