"""Isolated reliable Nano Banana 3 queue. No automatic resubmit on ambiguity."""
from functools import partial
import asyncio
import os
from uuid import uuid4

from queue_redis import (
    enqueue_reliable_job, reliable_job_was_enqueued, dequeue_reliable_job,
    ack_reliable_job, touch_reliable_job, get_redis,
)
from nano_banana_3_kie import NanoBanana3PendingError, NanoBanana3TaskFailed, NanoBanana3PreflightError

NB3_QUEUE = "workspace_nano_banana3"


class NanoBanana3EnqueueUnknown(RuntimeError):
    pass


async def enqueue_nb3_job(job, queue_name=None):
    if (job.get("provider") != "nano_banana_3" or job.get("kind") not in {"workspace_image_run", "telegram_nano_banana_3_run"}
            or not job.get("generation_id") or job.get("job_id") != job.get("generation_id")):
        raise ValueError("Invalid Nano Banana 3 queue job")
    try:
        return await enqueue_reliable_job(job, NB3_QUEUE, dedupe_ttl_sec=0)
    except Exception as exc:
        known = await reliable_job_was_enqueued(queue_name=NB3_QUEUE, job_id=job["job_id"])
        if known is True:
            return job["job_id"]
        if known is False:
            raise
        raise NanoBanana3EnqueueUnknown("Nano Banana 3 enqueue outcome unknown") from exc


def state_key(job):
    return "astrabot:nb3:submission:" + str(job["generation_id"])


async def process_nb3(job, processor, redis, *, settle_failure=None):
    """Persist a non-expiring submission fence before POST; resume only by saved ID."""
    key = state_key(job)
    state = await redis.get(key)
    if state == "terminal":
        return True
    if state and state.startswith("failed:"):
        if settle_failure is None:
            return False
        await settle_failure(job)
        await redis.set(key, "terminal")
        return True
    if state == "submitting":
        # No provider lookup by client ID is available. Hold for reconciliation.
        return False
    if state:
        if not state.startswith("task:") or not state[5:]:
            return False
        job["resume_task_id"] = state[5:]
    else:
        # Never trust arbitrary resume IDs from a new queue payload.
        job.pop("resume_task_id", None)

    async def before_submit():
        if not await redis.set(key, "submitting", nx=True):
            raise NanoBanana3PendingError("Submission already fenced")

    async def save_task(task_id):
        task = str(task_id).strip()
        if not task:
            raise NanoBanana3PendingError("Empty task ID")
        # Atomic compare-and-set. A terminal state must never be overwritten.
        changed = await redis.eval(
            """local s=redis.call('GET',KEYS[1])
            if s=='submitting' or s==ARGV[1] then
              redis.call('SET',KEYS[1],ARGV[1]); return 1
            end
            return 0""", 1, key, "task:" + task,
        )
        if not changed:
            raise NanoBanana3PendingError("Submission state changed")

    async def save_provider_usage(usage):
        task_id = usage.get("provider_task_id")
        if not task_id or await redis.get(key) != f"task:{task_id}":
            raise NanoBanana3PendingError("Usage does not match the saved task")
        from nano_banana_3_usage import persist_usage_state
        await persist_usage_state(redis, job, usage)

    try:
        await processor(job, on_provider_task_id=save_task,
                        on_provider_task_complete=save_provider_usage,
                        before_provider_submit=before_submit)
    except NanoBanana3PreflightError:
        # A concurrent worker may already have reserved or submitted this job.
        if not await redis.set(key, "failed:preflight", nx=True):
            raise
        if settle_failure is None:
            return False
        await settle_failure(job)
        await redis.set(key, "terminal")
        return True
    except NanoBanana3TaskFailed:
        current = await redis.get(key)
        if not current or not current.startswith("task:"):
            raise
        await redis.set(key, "failed:" + current[5:])
        if settle_failure is None:
            return False
        await settle_failure(job)
    await redis.set(key, "terminal")
    return True


async def nb3_worker(processor, *, settle_failure=None, enabled=False, pause=None):
    # Hard-off by default: a deployed worker must not consume paid KIE jobs
    # until the API, billing RPC contract and recovery path are explicitly enabled.
    if not enabled:
        return
    consumer = f"nb3:{os.getpid()}:{uuid4().hex}"
    while True:
        job = None
        try:
            read = dequeue_reliable_job
            if pause is not None:
                read = partial(pause.receive, "redis", read)
            job = await read(queue_name=NB3_QUEUE, consumer_name=consumer, stale_after_sec=300)
            if not job:
                continue
            if job.get("provider") != "nano_banana_3" or job.get("kind") not in {"workspace_image_run", "telegram_nano_banana_3_run"} or not job.get("generation_id"):
                # Do not run unrelated or malformed jobs.
                await ack_reliable_job(queue_name=NB3_QUEUE, job=job)
                continue

            async def heartbeat():
                while True:
                    await asyncio.sleep(30)
                    if await touch_reliable_job(queue_name=NB3_QUEUE, job=job) is not True:
                        raise RuntimeError("NanoBanana3 lease unavailable")

            task = asyncio.create_task(process_nb3(job, processor, await get_redis(), settle_failure=settle_failure))
            beat = asyncio.create_task(heartbeat())
            try:
                done, _ = await asyncio.wait({task, beat}, return_when=asyncio.FIRST_COMPLETED)
                if beat in done:
                    await beat
                if await task:
                    if await touch_reliable_job(queue_name=NB3_QUEUE, job=job) is True:
                        await ack_reliable_job(queue_name=NB3_QUEUE, job=job)
                # Uncertain tasks remain unacked for recovery/reconciliation.
            finally:
                for pending in (task, beat):
                    if not pending.done():
                        pending.cancel()
                await asyncio.gather(task, beat, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Leave the stream entry pending. Never blindly resubmit or refund.
            print("[nb3] deferred task for recovery", flush=True)
            await asyncio.sleep(2)
        finally:
            if job and pause is not None:
                pause.finished("redis")
