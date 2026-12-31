"""Kling 3.0 New queue and fake provider for the isolated Render staging pair."""
import asyncio
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

from kling3_kie_flow import Kling3KieError
from kling3_kie_recovery import Kling3Recovery

PREFIX = "nabex:stage:kling3-new:v1"
STAGE_API = "https://nabex-backend-stage.onrender.com"
VIDEO_URL = STAGE_API + "/staging/fixtures/robot-stage25-720p.mp4"
KINDS = {"tg_kling3_kie_run", "workspace_kling3_kie_run"}
WORKER_BOOT = uuid4().hex


def enabled():
    return (
        os.environ.get("NABEX_STAGE_TOAPIS_STANDARD") == "1"
        and os.environ.get("RENDER_SERVICE_ID") in {
            "srv-d8md6pjtqb8s73bugts0", "srv-d8m6vjjsq97s73a41fhg",
        }
        and urlsplit(os.environ.get("REDIS_URL", "")).hostname == "red-d8mcur3bc2fs73dr2d4g"
        and urlsplit(os.environ.get("SUPABASE_URL", "")).hostname == "hdvxbqublximmgbmmybl.supabase.co"
    )


def recovery(redis):
    async def create(*, request_id, callback_url, **inputs):
        value = json.dumps({"task_id": f"fixture-{request_id}", "callback_url": callback_url,
                            "accepted_by": WORKER_BOOT})
        if not await redis.set(f"{PREFIX}:accepted:{request_id}", value, nx=True):
            raise AssertionError("Duplicate Kling create reached staging stub")
        print(f"KLING3_STAGE_WAITING_FOR_RESTART job={request_id}", flush=True)
        # On every fixture request, acceptance is durable before the response is lost.
        raise Kling3KieError("Staging fixture accepted request and lost its response")

    async def status(task_id):
        job_id = task_id.removeprefix("fixture-")
        accepted = await redis.get(f"{PREFIX}:accepted:{job_id}")
        if not accepted or json.loads(accepted)["task_id"] != task_id:
            return {"code": 422}
        return {"code": 200, "data": {"taskId": task_id, "state": "success",
                "resultJson": json.dumps({"resultUrls": [VIDEO_URL]})}}

    return Kling3Recovery(redis, f"{PREFIX}:jobs", STAGE_API + "/staging/kling3-callback",
                         create=create, read_status=status)


async def enqueue(redis, job):
    if not enabled() or job.get("kind") not in KINDS:
        raise RuntimeError("Kling staging queue unavailable")
    job_id = job["job_id"]
    journal = recovery(redis)
    await journal.register(job_id, {"prompt": str(job.get("prompt") or "")}, metadata=job)
    return job_id


async def handle(redis, job_id):
    journal = recovery(redis)
    key = journal.key(job_id)
    if await redis.hget(key, "delivered"):
        return
    registered = json.loads(await redis.hget(key, "job"))
    job = registered["metadata"]
    await journal.submit(job_id)
    accepted = await redis.get(f"{PREFIX}:accepted:{job_id}")
    if not accepted:
        return
    fixture = json.loads(accepted)
    if fixture.get("accepted_by") == WORKER_BOOT:
        return
    token = fixture["callback_url"].rsplit("/", 1)[1]
    await journal.callback(job_id, token, {"data": {"taskId": fixture["task_id"]}})
    outcome = await journal.reconcile(job_id)
    if not outcome or outcome["status"] != "succeeded":
        return
    if job["kind"] == "workspace_kling3_kie_run":
        from app.routers import web_workspace_api as workspace

        generation_id = job["generation_id"]
        workspace._update_workspace_generation(generation_id, {
            "task_id": outcome["task_id"], "provider_video_url": VIDEO_URL, "status": "processing",
        })
        await workspace._finalize_workspace_generation_from_url(
            generation_id=generation_id, user_id=int(job["user_id"]), provider_video_url=VIDEO_URL,
        )
    else:
        from worker_redactor import tg_send_video_url

        if str(job.get("chat_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
            raise ValueError("Kling staging fixture is restricted to the pilot chat")
        # Telegram has no idempotency key for sendVideo. Claim before sending so
        # an ambiguous delivery does not generate another message on restart.
        if not await redis.hsetnx(key, "delivery_started", "1"):
            return
        await tg_send_video_url(int(job["chat_id"]), VIDEO_URL, caption="Kling 3.0 New · тестовый MP4")
    await redis.hset(key, "delivered", "1")
    print(f"KLING3_STAGE_QUEUE_DELIVERED job={job_id} origin={job['origin']}", flush=True)
    if job.get("charge_ref_id") and job.get("charge_tokens"):
        from db_supabase import supabase
        entries = await asyncio.to_thread(
            lambda: supabase.table("bot_balance_ledger").select("delta_tokens")
            .eq("ref_id", job["charge_ref_id"]).execute()
        )
        deltas = [int(row["delta_tokens"]) for row in entries.data or []]
        expected = -int(job["charge_tokens"])
        if deltas != [expected]:
            raise RuntimeError(f"Kling staging ledger mismatch: {deltas}")
        print(f"KLING3_STAGE_LEDGER_OK job={job_id} debit={-expected} refunds=0", flush=True)


async def consume(redis):
    if not enabled():
        raise RuntimeError("Kling fixture consumer is staging only")
    while True:
        async for key in redis.scan_iter(match=f"{PREFIX}:jobs:*"):
            try:
                await handle(redis, key.rsplit(":", 1)[1])
            except Exception as exc:
                print(f"KLING3_STAGE_QUEUE_ERROR type={type(exc).__name__}", flush=True)
        await asyncio.sleep(3)
