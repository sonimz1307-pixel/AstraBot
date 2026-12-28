"""Pilot-only transport for the regular image handlers on the isolated stage."""
import asyncio
import os

import httpx

from nano_pro_stage import API, WORKER, SIZES, guard, png
from nano_banana_pro_toapis import submit, read_result
from queue_redis import dequeue_job, enqueue_job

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


def bind_api():
    guard(API)
    import main
    from app.routers import web_workspace_api as ww

    async def route(job, queue_name=None):
        channel = ("telegram" if job.get("type") == "nano_banana_pro_new" else
                   "site" if job.get("provider") == "nano_banana_pro_new" else None)
        if channel:
            if str(job["user_id"]) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                raise ValueError("Staging pilot required")
            queue_name = QUEUES[channel]
        return await enqueue_job(job, queue_name=queue_name)
    main.enqueue_job = ww.enqueue_job = route


async def consume_ui(channel):
    guard(WORKER)
    import worker_gen
    from app.routers import web_workspace_api as ww
    from app.services.workspace_worker_jobs import process_workspace_image_job
    from nano_pro_refund import refund
    worker_gen.handle_nano_banana_pro_new = ww.handle_nano_banana_pro_new = fixture
    while True:
        job = await dequeue_job(queue_name=QUEUES[channel], timeout_sec=3)
        if not job:
            continue
        try:
            if str(job.get("user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                raise ValueError("Unexpected pilot")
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
            print(f"[nano-pro-stage] {channel} handler error: {type(exc).__name__}", flush=True)
