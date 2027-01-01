"""HappyWan Standard acceptance in the two isolated Render staging services."""
import asyncio
import hashlib
import os
from pathlib import Path
from time import time
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from nano_pro_stage import API, WORKER, guard
from queue_redis import (
    ack_reliable_job, dequeue_reliable_job, enqueue_reliable_job, get_redis,
    reliable_job_was_enqueued,
)
from billing_db import add_tokens, resolve_billing_user_id, supabase

QUEUE = "stage_happywan_toapis_ui_v2"
CONFIRMED_QUEUE = "stage_happywan_confirmed_ui_v1"
ENDPOINT = "https://api.toapis.com/v1/videos/generations"
BASE = "https://nabex-backend-stage.onrender.com"
FIXTURE = "/staging/fixtures/robot-stage25-720p.mp4"
CASES = ("success", "failure")
CHANNELS = ("site", "telegram")
TEST_COST = 1
QUOTE_SECONDS = 600
RESULT_SECONDS = 86400
EXPECTED = {
    "success": "Получите тестовый MP4 с роботом (4 секунды, 720p). Будет списан 1 тестовый токен.",
    "failure": "Воспроизведём сбой. Спишем и вернём 1 тестовый токен. Итоговое списание — 0.",
}


class QuoteRequest(BaseModel):
    case: Literal["success", "failure"]


class ConfirmRequest(BaseModel):
    quote_id: UUID


def ui_state(ref):
    return f"{CONFIRMED_QUEUE}:{ref}"


async def owned_request(redis, ref, owner):
    saved = await redis.hgetall(ui_state(ref))
    if saved.get("owner") != owner:
        raise HTTPException(404, "Заявка не найдена или срок хранения истёк.")
    return saved


def identity(channel, case):
    if channel not in CHANNELS or case not in CASES:
        raise ValueError("Unknown HappyWan staging case")
    return str(uuid5(NAMESPACE_URL, f"{QUEUE}/{channel}/{case}"))


async def enqueue(channel, case):
    guard(API)
    ref = identity(channel, case)
    await enqueue_reliable_job({"job_id": ref, "channel": channel, "case": case},
                               queue_name=QUEUE, dedupe_ttl_sec=86400)
    return ref


def ledger(ref):
    uid = resolve_billing_user_id(int(os.environ["KLING45_PILOT_TELEGRAM_ID"]))
    return supabase.table("bot_balance_ledger").select("id,delta_tokens,reason").eq(
        "ref_id", ref).eq("telegram_user_id", uid).execute().data


def settle(ref, refund=False):
    amount = TEST_COST if refund else -TEST_COST
    reason = "happywan_video_refund" if refund else "happywan_video"
    op = str(uuid5(NAMESPACE_URL, ref + "/" + reason))
    def verified(rows):
        return [r["delta_tokens"] for r in rows if r["reason"] == reason and r["id"] == op] == [amount]
    rows = ledger(ref)
    if verified(rows):
        return
    if refund and not any(r["delta_tokens"] == -TEST_COST and r["reason"] == "happywan_video" for r in rows):
        raise RuntimeError("Missing staging debit")
    try:
        add_tokens(int(os.environ["KLING45_PILOT_TELEGRAM_ID"]), amount, reason=reason,
                   ref_id=ref, ledger_id=op, meta={"staging_fixture": True})
    except Exception:
        if not verified(ledger(ref)):
            raise
    if not verified(ledger(ref)):
        raise RuntimeError("Ledger operation not confirmed")


def routes(app, authenticate):
    guard(API)

    def pilot(request, *, write=False):
        user = authenticate(request)
        owner = str((user or {}).get("telegram_user_id"))
        if owner != os.environ["KLING45_PILOT_TELEGRAM_ID"] or (write and request.headers.get("origin") != BASE):
            raise HTTPException(403, "Откройте страницу из авторизованной сессии Nabex Stage Bot.")
        return owner

    @app.get("/staging/happywan", response_class=HTMLResponse)
    async def studio():
        return HTMLResponse(Path(__file__).with_name("happywan_confirmation_stage.html").read_text(encoding="utf-8"),
                            headers={"Cache-Control": "no-store"})

    @app.post("/staging/happywan/quote")
    async def quote(body: QuoteRequest, request: Request):
        owner = pilot(request, write=True)
        redis = await get_redis(CONFIRMED_QUEUE)
        ref = str(uuid4())
        async with redis.pipeline(transaction=True) as tx:
            tx.hset(ui_state(ref), mapping={"owner": owner, "case": body.case, "expires_at": int(time()) + QUOTE_SECONDS})
            tx.expire(ui_state(ref), RESULT_SECONDS)
            await tx.execute()
        return {"id": ref, "case": body.case, "cost_tokens": TEST_COST, "expected": EXPECTED[body.case]}

    @app.get("/staging/happywan/ready")
    async def ready():
        redis = await get_redis(QUEUE)
        return {"ready": bool(await redis.exists(QUEUE + ":video"))}

    @app.post("/staging/happywan/run/{case}")
    async def start(case: Literal["success", "failure"], body: ConfirmRequest, request: Request):
        owner = pilot(request, write=True)
        ref = str(body.quote_id)
        redis = await get_redis(CONFIRMED_QUEUE)
        saved = await owned_request(redis, ref, owner)
        if saved["case"] != case:
            raise HTTPException(409, "Сценарий изменился. Откройте подтверждение заново.")
        if not saved.get("status"):
            if int(saved["expires_at"]) <= time():
                raise HTTPException(410, "Подтверждение устарело. Выберите сценарий заново.")
            try:
                await enqueue_reliable_job({"job_id": ref, "case": case}, queue_name=CONFIRMED_QUEUE,
                                           dedupe_ttl_sec=RESULT_SECONDS)
            except Exception as exc:
                if not await reliable_job_was_enqueued(queue_name=CONFIRMED_QUEUE, job_id=ref):
                    raise HTTPException(503, "Статус отправки пока неизвестен. Повторите подтверждение этой заявки.") from exc
            await redis.hsetnx(ui_state(ref), "status", "queued")
        return {"id": ref}

    @app.get("/staging/happywan/jobs/{job_id}")
    async def status(job_id: UUID, request: Request, response: Response):
        owner = pilot(request)
        ref = str(job_id)
        redis = await get_redis(CONFIRMED_QUEUE)
        saved = await owned_request(redis, ref, owner)
        response.headers["Cache-Control"] = "no-store"
        return {
            "id": ref, "case": saved["case"], "status": saved.get("status", "awaiting_confirmation"),
            "charged_tokens": int(saved.get("charged_tokens", 0)),
            "refunded_tokens": int(saved.get("refunded_tokens", 0)),
            "video_url": f"/staging/happywan/jobs/{ref}/video" if saved.get("status") == "delivered" else None,
        }

    @app.get("/staging/happywan/jobs/{job_id}/video")
    async def job_video(job_id: UUID, request: Request):
        owner = pilot(request)
        ref = str(job_id)
        redis = await get_redis(CONFIRMED_QUEUE)
        saved = await owned_request(redis, ref, owner)
        data = await redis.get(ui_state(ref) + ":video") if saved.get("status") == "delivered" else None
        if not data:
            raise HTTPException(404, "Видео этой заявки пока недоступно.")
        return Response(bytes.fromhex(data), media_type="video/mp4", headers={"Cache-Control": "no-store"})

    @app.get("/staging/happywan/result.mp4")
    async def video():
        redis = await get_redis(QUEUE)
        data = await redis.get(QUEUE + ":video")
        if not data:
            raise HTTPException(404)
        return Response(bytes.fromhex(data), media_type="video/mp4")


async def fixture_video(ref, case):
    payload = {"model": "happywan", "prompt": "NABEX robot waving", "duration": 4,
               "resolution": "720p", "ratio": "16:9", "audio": False}
    task = "tsk_vid_" + ref.replace("-", "")
    async def mock(request):
        if request.method == "POST" and str(request.url) == ENDPOINT:
            import json
            if json.loads(request.content) != payload:
                raise ValueError("Invalid HappyWan request")
            return httpx.Response(200, json={"id": task, "status": "queued"})
        if request.method == "GET" and str(request.url) == ENDPOINT + "/" + task:
            return httpx.Response(200, json={"id": task, "status": "failed"} if case == "failure"
                                  else {"id": task, "status": "completed", "result": {"data": [{"url": BASE + FIXTURE}]}})
        raise ValueError("Unexpected mock request")
    async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
        created = (await client.post(ENDPOINT, json=payload)).raise_for_status().json()
        result = (await client.get(ENDPOINT + "/" + created["id"])).raise_for_status().json()
    if result["id"] != created["id"]:
        raise RuntimeError("Task ID mismatch")
    if result["status"] == "failed":
        return None
    url = result["result"]["data"][0]["url"]
    if result["status"] != "completed" or url != BASE + FIXTURE:
        raise RuntimeError("Unexpected provider media")
    async with httpx.AsyncClient(timeout=45) as http:
        data = (await http.get(url)).raise_for_status().content
    if data[4:8] != b"ftyp":
        raise ValueError("Invalid MP4")
    return data


async def process(redis, channel, case):
    from staging_video_moderation import VideoOutputRejected, review_bytes

    ref = identity(channel, case)
    state = QUEUE + ":" + ref
    if await redis.hget(state, "status") in ("refunded", "delivered"):
        return
    await asyncio.to_thread(settle, ref)
    data = await fixture_video(ref, case)
    if data is not None:
        try:
            await review_bytes(data)
        except VideoOutputRejected:
            data = None
    if data is None:
        await asyncio.to_thread(settle, ref, True)
        await asyncio.to_thread(settle, ref, True)
        rows = await asyncio.to_thread(ledger, ref)
        if sorted(row["delta_tokens"] for row in rows) != [-TEST_COST, TEST_COST]:
            raise RuntimeError("Duplicate or missing ledger operation")
        await redis.hset(state, mapping={"status":"refunded"})
        print(f"HAPPYWAN_ACCEPT {channel} failure debit=1 refunds=1 net=0", flush=True)
        return
    if channel == "site":
        await redis.set(QUEUE + ":video", data.hex())
    else:
        if not await redis.hsetnx(state, "sending", 1):
            raise RuntimeError("Telegram delivery already attempted")
        async with httpx.AsyncClient(timeout=45) as http:
            send = await http.post("https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendVideo",
                                   data={"chat_id":os.environ["KLING45_PILOT_TELEGRAM_ID"],"caption":"HappyWan Standard · staging · заглушка"},
                                   files={"video":("happywan.mp4",data,"video/mp4")})
            reply = send.json()
            if not reply.get("ok") or reply["result"]["video"]["file_size"] != len(data):
                raise RuntimeError("Telegram delivery not confirmed")
            await redis.hset(state, "message", reply["result"]["message_id"])
    await redis.hset(state, mapping={"status":"delivered","sha256":hashlib.sha256(data).hexdigest()})
    print(f"HAPPYWAN_ACCEPT {channel} delivered bytes={len(data)} sha256={hashlib.sha256(data).hexdigest()}",flush=True)


async def confirmed_fixture_video(case):
    from staging_video_moderation import review_bytes

    if case == "failure":
        return None
    path = Path(__file__).with_name("tests") / "fixtures" / "robot-stage25-720.mp4"
    data = await asyncio.to_thread(path.read_bytes)
    if data[4:8] != b"ftyp":
        raise ValueError("Invalid HappyWan MP4 fixture")
    await review_bytes(data)
    return data


async def process_confirmed(redis, job):
    from staging_video_moderation import VideoOutputRejected

    ref = job["job_id"]
    state = ui_state(ref)
    saved = await redis.hgetall(state)
    if saved.get("case") != job["case"] or saved.get("owner") != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
        return
    status = saved.get("status")
    if status in ("refunded", "delivered"):
        return
    if status != "refunding":
        await redis.hset(state, "status", "processing")
        await asyncio.to_thread(settle, ref)
        await redis.hset(state, "charged_tokens", TEST_COST)
        try:
            data = await confirmed_fixture_video(job["case"])
        except (OSError, ValueError, VideoOutputRejected) as exc:
            print(f"HAPPYWAN_CONFIRMATION {ref} fixture_error={type(exc).__name__}", flush=True)
            data = None
        if data is not None:
            await redis.set(state + ":video", data.hex(), ex=RESULT_SECONDS)
            await redis.hset(state, "status", "delivered")
            print(f"HAPPYWAN_CONFIRMATION {ref} delivered debit={TEST_COST}", flush=True)
            return
        await redis.hset(state, "status", "refunding")
    await asyncio.to_thread(settle, ref, True)
    await redis.hset(state, mapping={"status": "refunded", "refunded_tokens": TEST_COST})
    print(f"HAPPYWAN_CONFIRMATION {ref} refunded debit={TEST_COST} refunds={TEST_COST} net=0", flush=True)


async def consume_confirmed():
    guard(WORKER)
    redis = await get_redis(CONFIRMED_QUEUE)
    while True:
        job = await dequeue_reliable_job(queue_name=CONFIRMED_QUEUE, consumer_name="happywan-confirmed-stage",
                                         timeout_sec=2, stale_after_sec=120)
        if job:
            try:
                await process_confirmed(redis, job)
                await ack_reliable_job(queue_name=CONFIRMED_QUEUE, job=job)
            except Exception as exc:
                print(f"HAPPYWAN_CONFIRMATION {job['job_id']} retry={type(exc).__name__}", flush=True)


async def consume():
    guard(WORKER)
    redis = await get_redis(QUEUE)
    while True:
        job = await dequeue_reliable_job(queue_name=QUEUE, consumer_name="happywan-stage",timeout_sec=2,stale_after_sec=120)
        if job:
            try:
                await process(redis, job["channel"], job["case"])
                await ack_reliable_job(queue_name=QUEUE, job=job)
            except Exception as exc:
                print(f"HAPPYWAN_STAGE_ERROR {job['channel']} {job['case']} {type(exc).__name__}",flush=True)
