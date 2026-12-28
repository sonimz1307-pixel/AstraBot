"""Isolated reliable GPT Image 2.6 queue. No automatic resubmit on ambiguity."""
from functools import partial
import asyncio
import os
from uuid import uuid4

from queue_redis import (
    enqueue_reliable_job, reliable_job_was_enqueued, dequeue_reliable_job,
    ack_reliable_job, touch_reliable_job, get_redis,
)
from gpt_image_26_kie import GPTImage26KIEPendingError, GPTImage26TaskFailed, GPTImage26PreflightError

IMAGE26_QUEUE = "workspace_gpt_image26"


class Image26EnqueueUnknown(RuntimeError):
    pass


async def enqueue_image26_job(job, queue_name=None):
    try:
        return await enqueue_reliable_job(job, IMAGE26_QUEUE, dedupe_ttl_sec=0)
    except Exception as exc:
        known = await reliable_job_was_enqueued(queue_name=IMAGE26_QUEUE, job_id=job["job_id"])
        if known is True:
            return job["job_id"]
        if known is False:
            raise
        raise Image26EnqueueUnknown("GPT Image 2.6 enqueue outcome unknown") from exc


def state_key(job):
    return "astrabot:image26:submission:" + str(job["generation_id"])


async def process_image26(job, processor, redis, *, settle_failure=None):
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
            raise GPTImage26KIEPendingError("Submission already fenced")

    async def save_task(task_id):
        task = str(task_id).strip()
        if not task:
            raise GPTImage26KIEPendingError("Empty task ID")
        # Atomic compare-and-set. A terminal state must never be overwritten.
        changed = await redis.eval(
            """local s=redis.call('GET',KEYS[1])
            if s=='submitting' or s==ARGV[1] then
              redis.call('SET',KEYS[1],ARGV[1]); return 1
            end
            return 0""", 1, key, "task:" + task,
        )
        if not changed:
            raise GPTImage26KIEPendingError("Submission state changed")

    try:
        await processor(job, on_provider_task_id=save_task, before_provider_submit=before_submit)
    except GPTImage26PreflightError:
        current = await redis.get(key)
        if current is not None:
            raise
        await redis.set(key, "failed:preflight")
        if settle_failure is None:
            return False
        await settle_failure(job)
        await redis.set(key, "terminal")
        return True
    except GPTImage26TaskFailed:
        current = await redis.get(key)
        if not current or not current.startswith("task:"):
            raise
        await redis.set(key, "failed:" + current[5:])
        if settle_failure is None:
            return False
        await settle_failure(job)
    await redis.set(key, "terminal")
    return True


async def image26_worker(processor, *, settle_failure=None, pause=None):
    consumer = f"image26:{os.getpid()}:{uuid4().hex}"
    while True:
        job = None
        try:
            read = dequeue_reliable_job
            if pause is not None:
                read = partial(pause.receive, "redis", read)
            job = await read(queue_name=IMAGE26_QUEUE, consumer_name=consumer, stale_after_sec=300)
            if not job:
                continue
            if job.get("provider") != "gpt_image_26" or job.get("kind") not in {"workspace_image_run", "telegram_gpt_image_26_run"} or not job.get("generation_id"):
                # Do not run unrelated or malformed jobs.
                await ack_reliable_job(queue_name=IMAGE26_QUEUE, job=job)
                continue

            async def heartbeat():
                while True:
                    await asyncio.sleep(30)
                    if await touch_reliable_job(queue_name=IMAGE26_QUEUE, job=job) is not True:
                        raise RuntimeError("Image26 lease unavailable")

            task = asyncio.create_task(process_image26(job, processor, await get_redis(), settle_failure=settle_failure))
            beat = asyncio.create_task(heartbeat())
            try:
                done, _ = await asyncio.wait({task, beat}, return_when=asyncio.FIRST_COMPLETED)
                if beat in done:
                    await beat
                if await task:
                    if await touch_reliable_job(queue_name=IMAGE26_QUEUE, job=job) is True:
                        await ack_reliable_job(queue_name=IMAGE26_QUEUE, job=job)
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
            print("[image26] deferred task for recovery", flush=True)
            await asyncio.sleep(2)
        finally:
            if job and pause is not None:
                pause.finished("redis")
