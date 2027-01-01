"""Opt-in durable queue shared by the two Nano Banana Pro entry points."""
import asyncio
import os
from functools import partial
from uuid import uuid4

from queue_redis import (
    ack_reliable_job, dequeue_reliable_job, enqueue_job, enqueue_reliable_job,
    enqueue_telegram_repeat_once, get_redis, reliable_job_was_enqueued, touch_reliable_job,
)

QUEUE = "nano-pro-image-v1"


class NanoProEnqueueUnknown(RuntimeError):
    pass


async def enqueue_nano_pro(job, queue_name=None):
    if os.getenv("NANO_PRO_RELIABLE_ROUTE") != "1":
        if job.get("telegram_repeat"):
            return await enqueue_telegram_repeat_once(job, queue_name=queue_name or "gen")
        return await enqueue_job(job, queue_name=queue_name)
    jid = job.get("generation_id") or job["job_id"]
    job = dict(job, job_id=jid)
    try:
        return await enqueue_reliable_job(job, QUEUE)
    except Exception as exc:
        known = await reliable_job_was_enqueued(queue_name=QUEUE, job_id=jid)
        if known is True:
            return jid
        if known is None:
            raise NanoProEnqueueUnknown(jid) from exc
        raise


async def process(job, redis):
    key = f"nano-pro:delivery:{job['job_id']}"
    site = job.get("kind") == "workspace_image_run" and job.get("provider") == "nano_banana_pro_new"
    telegram = job.get("type") == "nano_banana_pro_new"
    if not (site or telegram):
        raise ValueError("Unexpected job on Nano Pro queue")

    if site:
        from app.services.workspace_worker_jobs import _image26_generation_row, process_workspace_image_job

        async def generation():
            return await asyncio.to_thread(_image26_generation_row, job["generation_id"], job["user_id"])
        row = await generation()
        if row["status"] == "failed" or (row["status"] == "completed" and row.get("image_url")):
            return True
    previous = await redis.get(key)
    if previous and (previous == "finished" or previous.startswith("message:")):
        return True
    # An expired consumer lease alone cannot prove that a paid submission failed.
    if not await redis.set(key, "processing", nx=True):
        return False
    if site:
        await process_workspace_image_job(job)
        row = await generation()
        if row["status"] != "failed" and not (row["status"] == "completed" and row.get("image_url")):
            return False
    else:
        from worker_gen import handle_job

        async def record_message(message_id):
            await redis.set(key, f"message:{int(message_id)}", ex=604800)

        await handle_job(job, nano_pro_receipt=record_message)
        if (await redis.get(key) or "").startswith("message:"):
            return True
    await redis.set(key, "finished", ex=604800)
    return True


async def consume_nano_pro(*, pause=None):
    consumer = f"nano-pro:{uuid4().hex}"
    read = dequeue_reliable_job if pause is None else partial(pause.receive, "redis", dequeue_reliable_job)
    while True:
        job = None
        try:
            job = await read(queue_name=QUEUE, consumer_name=consumer, stale_after_sec=90)
            if not job:
                continue
            async def keep_lease():
                while True:
                    await asyncio.sleep(20)
                    if await touch_reliable_job(queue_name=QUEUE, job=job) is not True:
                        raise RuntimeError("Lost Nano Pro queue lease")

            task = asyncio.create_task(process(job, await get_redis(QUEUE)))
            lease = asyncio.create_task(keep_lease())
            try:
                done, _ = await asyncio.wait((task, lease), return_when=asyncio.FIRST_COMPLETED)
                if lease in done:
                    await lease
                if await task and await touch_reliable_job(queue_name=QUEUE, job=job) is True:
                    await ack_reliable_job(queue_name=QUEUE, job=job)
                elif not task.result():
                    print(f"[nano-pro] reconciliation required job={job['job_id']}", flush=True)
            finally:
                for pending in (task, lease):
                    pending.cancel()
                await asyncio.gather(task, lease, return_exceptions=True)
        except Exception as exc:
            print(f"[nano-pro] entry remains pending: {type(exc).__name__}", flush=True)
            await asyncio.sleep(2)
        finally:
            if job and pause is not None:
                pause.finished("redis")
