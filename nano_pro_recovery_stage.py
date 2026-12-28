"""Restart acceptance and durable consumption, isolated to the staging pilot."""
import asyncio
import io
import os
from contextvars import ContextVar
from uuid import uuid4, uuid5, NAMESPACE_URL

import httpx
from PIL import Image
from queue_redis import (ack_reliable_job, dequeue_reliable_job, enqueue_reliable_job,
                         get_redis, touch_reliable_job, _ensure_reliable_group)
from nano_pro_stage import API, WORKER, guard

QUEUE = "stage_nbp_ui_dedicated_v1"
BOOT = uuid4().hex
PREFIX = "stage:nbp:restart:v1"
IDS = {c: str(uuid5(NAMESPACE_URL, PREFIX + c)) for c in ("site", "telegram")}
current = ContextVar("stage_nbp_delivery", default=None)


def install_sender(worker):
    guard(WORKER)
    original = worker.tg_send_photo_bytes
    async def send(*args, **kwargs):
        record = current.get()
        if record is None:
            return await original(*args, **kwargs)
        redis, key = record
        if not await redis.hsetnx(key, "sending", 1):
            previous = await redis.hget(key, "message")
            if previous:
                return int(previous)
            raise RuntimeError("Delivery requires reconciliation")
        message = await original(*args, **kwargs)
        if not message:
            raise RuntimeError("Missing Telegram receipt")
        await redis.hset(key, "message", message)
        return message
    worker.tg_send_photo_bytes = send


async def prepare():
    guard(API)
    from app.routers import web_workspace_api as ww
    from nano_pro_ui_stage import TEST_PROMPT
    redis = await get_redis(QUEUE)
    pilot = int(os.environ["KLING45_PILOT_TELEGRAM_ID"])
    for channel, jid in IDS.items():
        job = dict(job_id=jid, user_id=pilot, prompt=TEST_PROMPT, resolution="1K",
                   aspect_ratio="1:1", output_format="png")
        if channel == "site":
            row = dict(id=jid, user_id=str(pilot), provider="nano_banana_pro_new",
                       model="nano-banana-pro", mode="text_to_image", prompt=TEST_PROMPT,
                       status="queued", origin="workspace_image", resolution="1K", aspect_ratio="1:1")
            def ensure():
                table = ww.supabase.table(ww._WORKSPACE_IMAGE_GENERATIONS_TABLE)
                if not table.select("id").eq("id", jid).execute().data:
                    ww._insert_workspace_image_generation(row)
            await asyncio.to_thread(ensure)
            job.update(generation_id=jid, run_prompt=TEST_PROMPT, provider=row["provider"],
                       model=row["model"], mode=row["mode"], kind="workspace_image_run")
        else:
            job.update(type="nano_banana_pro_new", chat_id=pilot)
        await enqueue_reliable_job(job, QUEUE, dedupe_ttl_sec=0)


async def keep_alive(job):
    while True:
        await asyncio.sleep(8)
        if not await touch_reliable_job(queue_name=QUEUE, job=job):
            return


async def consume(process):
    guard(WORKER)
    from app.services.workspace_worker_jobs import _image26_generation_row
    redis = await get_redis(QUEUE)
    while True:
        job = await dequeue_reliable_job(queue_name=QUEUE, consumer_name=BOOT, timeout_sec=2, stale_after_sec=35)
        if not job:
            continue
        jid = job["job_id"]
        key = PREFIX + ":job:" + jid
        probe = jid in IDS.values()
        if probe:
            await redis.hsetnx(key, "first_worker", BOOT)
            if await redis.hget(key, "first_worker") == BOOT:
                continue  # Deliberately leave pending until a different worker receives it.
        lease = asyncio.create_task(keep_alive(job))
        token = current.set((redis, key) if job.get("type") == "nano_banana_pro_new" else None)
        try:
            receipt = await redis.hgetall(key)
            if receipt.get("sending") and not receipt.get("message"):
                continue  # Ambiguous Telegram outcome: never repeat an external send.
            site_done = False
            if job.get("generation_id") and job.get("provider") == "nano_banana_pro_new":
                existing = await asyncio.to_thread(_image26_generation_row, job["generation_id"], job["user_id"])
                site_done = existing["status"] in ("completed", "failed")
            if not site_done and not receipt.get("done") and not receipt.get("message"):
                await process(job)
            if probe and jid == IDS["site"]:
                row = await asyncio.to_thread(_image26_generation_row, jid, job["user_id"])
                if row.get("status") != "completed" or not row.get("image_url"):
                    raise RuntimeError("No completed site result")
                async with httpx.AsyncClient(timeout=20) as client:
                    response = await client.get(row["image_url"])
                    response.raise_for_status()
                    with Image.open(io.BytesIO(response.content)) as img:
                        img.load()
                        if img.format != "PNG" or img.size != (1024, 1024):
                            raise RuntimeError("Unexpected image")
                await redis.hset(key, "png", "1024x1024")
            if probe and jid == IDS["telegram"] and not await redis.hget(key, "message"):
                raise RuntimeError("Missing Telegram delivery")
            await redis.hset(key, mapping={"done": 1, "finished_worker": BOOT})
            if not probe:
                await redis.expire(key, 604800)
            await ack_reliable_job(queue_name=QUEUE, job=job)
        except Exception as exc:
            if probe:
                await redis.hset(key, "error_type", type(exc).__name__)
            print(f"[stage-nbp-recovery] job={jid} pending: {type(exc).__name__}", flush=True)
        finally:
            current.reset(token)
            lease.cancel()
            await asyncio.gather(lease, return_exceptions=True)


def register(app):
    guard(API)
    app.on_event("startup")(prepare)

    @app.get("/staging/nano-pro/restart-results")
    async def results():
        redis = await get_redis(QUEUE)
        stream, group = await _ensure_reliable_group(QUEUE)
        pending = await redis.xpending(stream, group)
        from app.services.workspace_worker_jobs import _image26_generation_row
        site = await asyncio.to_thread(_image26_generation_row, IDS["site"], os.environ["KLING45_PILOT_TELEGRAM_ID"])
        return {"pending": pending["pending"], "site_status": site["status"],
                "fixture_png": site.get("image_url"), "jobs": {
            c: await redis.hgetall(PREFIX + ":job:" + jid) for c, jid in IDS.items()}}
