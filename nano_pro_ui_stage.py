"""Pilot-only transport for the regular image handlers on the isolated stage."""
import asyncio
import os
import io
from uuid import uuid4

from PIL import Image

import httpx

import nano_pro_recovery_stage as recovery
from nano_pro_stage import API, WORKER, SIZES, guard, png
from nano_banana_pro_toapis import submit, read_result
from queue_redis import dequeue_job, enqueue_job, get_redis

TEST_PROMPT = "NABEX robot image"
FAIL_PROMPT = "NABEX robot image refund"
QUEUES = {"site": "stage_nbp_ui_site", "telegram": "stage_nbp_ui_telegram"}


async def fixture(prompt, *, resolution, **kwargs):
    async def respond(req):
        if req.method == "POST":
            return httpx.Response(200, json={"id": "ui-fixture"})
        if req.url.host == "fixture.invalid":
            return httpx.Response(200, content=png(SIZES[resolution]))
        return httpx.Response(200, json={"status": "failed"} if prompt == FAIL_PROMPT else
                              {"status": "completed", "result": {"data": [{"url": "https://fixture.invalid/result"}]}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        task = await submit(client, "fixture", prompt, resolution, "1:1")
        url = await read_result(client, "fixture", task)
        return (await client.get(url)).content, "png"


DEDICATED = "stage_nbp_ui_dedicated_v1"
CONTROL = "stage:nbp:split:v1"


def job_channel(job):
    if job.get("type") == "nano_banana_pro_new":
        return "telegram"
    if job.get("provider") == "nano_banana_pro_new":
        return "site"


async def probe_result(job, source, redis):
    case = job["split_case"]
    if case == "legacy":
        await redis.hset(CONTROL + ":results", "legacy_started", source)
        for _ in range(240):
            if await redis.get(CONTROL + ":enabled") == "1":
                break
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError("Timed out waiting for cutover")
    data, _ = await fixture(TEST_PROMPT, resolution=job["resolution"])
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        if image.format != "PNG" or image.size != (SIZES[job["resolution"]],) * 2:
            raise RuntimeError("Unexpected fixture dimensions")
        receipt = f"{source} {image.format} {image.width}x{image.height}"
    await redis.hset(CONTROL + ":results", case, receipt)
    await redis.hincrby(CONTROL + ":counts", case, 1)
    print(f"[nbp-split] {case} {receipt}", flush=True)


async def prove_split(site_enqueue, tg_enqueue):
    redis = await get_redis()
    run = uuid4().hex
    if await redis.get(CONTROL + ":enabled") or not await redis.set(CONTROL + ":run", run, nx=True, ex=900):
        return
    base = {"user_id": os.environ["KLING45_PILOT_TELEGRAM_ID"], "split_probe": run,
            "prompt": TEST_PROMPT}
    site = {"provider": "nano_banana_pro_new"}
    telegram = {"type": "nano_banana_pro_new"}
    await site_enqueue(dict(base, **site, job_id=f"{run}-legacy", resolution="1K", split_case="legacy"))
    for _ in range(240):
        if await redis.hget(CONTROL + ":results", "legacy_started") == "site":
            break
        await asyncio.sleep(0.5)
    else:
        raise RuntimeError("Legacy staging consumer did not acknowledge the fixture")
    await redis.set(CONTROL + ":enabled", "1")
    for channel, kind, send in (("site", site, site_enqueue), ("telegram", telegram, tg_enqueue)):
        for size in SIZES:
            await send(dict(base, **kind, job_id=f"{run}-{channel}-{size}", resolution=size, split_case=f"{channel}-{size}"))


def bind_api(app):
    guard(API)
    import main
    from app.routers import web_workspace_api as ww

    async def route(job, queue_name=None):
        channel = job_channel(job)
        if channel:
            if str(job["user_id"]) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                raise ValueError("Staging pilot required")
            redis = await get_redis()
            queue_name = DEDICATED if await redis.get(CONTROL + ":enabled") == "1" else QUEUES[channel]
        if queue_name == DEDICATED:
            job.setdefault("job_id", str(uuid4()))
            return await recovery.enqueue_reliable_job(job, DEDICATED)
        return await enqueue_job(job, queue_name=queue_name)
    main.enqueue_job = ww.enqueue_job = route
    recovery.register(app)

    @app.on_event("startup")
    async def cutover():
        await prove_split(ww.enqueue_job, main.enqueue_job)

    @app.get("/staging/nano-pro/split-results")
    async def results():
        redis = await get_redis()
        return {"enabled": await redis.get(CONTROL + ":enabled"),
                "receipts": await redis.hgetall(CONTROL + ":results"),
                "counts": await redis.hgetall(CONTROL + ":counts")}


async def consume_ui(source):
    guard(WORKER)
    import worker_gen
    from app.routers import web_workspace_api as ww
    from app.services.workspace_worker_jobs import process_workspace_image_job
    from nano_pro_refund import refund
    worker_gen.handle_nano_banana_pro_new = ww.handle_nano_banana_pro_new = fixture
    async def process(job):
        try:
            if str(job.get("user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                raise ValueError("Unexpected pilot")
            channel = job_channel(job)
            if not channel or source not in ("dedicated", channel):
                raise ValueError("Incorrect staging queue")
            if "split_probe" in job:
                redis = await get_redis()
                if job["split_probe"] == await redis.get(CONTROL + ":run"):
                    await probe_result(job, source, redis)
                return
            if channel == "site" and job.get("provider") == "nano_banana_pro_new":
                await process_workspace_image_job(job)
            elif channel == "telegram" and job.get("type") == "nano_banana_pro_new":
                await worker_gen.handle_job(job)
            else:
                raise ValueError("Unexpected image job")
            if job["prompt"] == FAIL_PROMPT:
                cost = job.get("charge_tokens") if channel == "site" else job["cost"]
                ref = job.get("charge_ref_id") if channel == "site" else job["job_id"]
                await asyncio.to_thread(refund, job["user_id"], cost, ref, "nano_banana_pro_new_refund")
        except Exception as exc:
            if source == "dedicated":
                raise
            print(f"[nano-pro-stage] {source} handler error: {type(exc).__name__}", flush=True)

    if source == "dedicated":
        recovery.install_sender(worker_gen)
        await recovery.consume(process)
        return
    if source == "site":
        from worker_workspace_image import _consume_queue, image_sem
        await _consume_queue(queue_name=QUEUES[source], sem=image_sem, processor=process,
                             queue_label="stage-nano-pro-legacy")
        return
    queue = DEDICATED if source == "dedicated" else QUEUES[source]
    while True:
        job = await dequeue_job(queue_name=queue, timeout_sec=3)
        if job:
            await process(job)
