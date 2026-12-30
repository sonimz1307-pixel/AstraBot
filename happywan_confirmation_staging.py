"""Standalone HappyWan confirmation flow for the isolated staging bot."""

import asyncio
import json
import os
from pathlib import Path
from time import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from queue_redis import (
    ack_reliable_job,
    dequeue_reliable_job,
    enqueue_reliable_job,
    get_redis,
    reliable_job_was_enqueued,
)

CONFIRMED_QUEUE = "stage_happywan_confirmed_ui_v1"
BASE = "https://nabex-backend-stage.onrender.com"
FIXTURE = Path(__file__).with_name("tests") / "fixtures" / "happywan-confirmation.mp4"
TEST_COST = 1
QUOTE_SECONDS = 600
RESULT_SECONDS = 86400
EXPECTED = {
    "success": "Получите тестовый MP4 с роботом (4 секунды, 720p). Будет списан 1 тестовый токен.",
    "failure": "Воспроизведём сбой. Спишем и вернём 1 тестовый токен. Итоговое списание — 0.",
}


def require_staging():
    if os.environ.get("HAPPYWAN_CONFIRMATION_STAGING") != "1":
        raise RuntimeError("HappyWan confirmation requires explicit staging mode")

    from kling45_render_staging import REDIS_HOST, SUPABASE_URL

    if os.environ.get("SUPABASE_URL", "").rstrip("/") != SUPABASE_URL:
        raise RuntimeError("HappyWan confirmation requires staging Supabase")
    redis_url = urlsplit(os.environ.get("REDIS_URL", ""))
    if redis_url.scheme not in {"redis", "rediss"} or redis_url.hostname != REDIS_HOST:
        raise RuntimeError("HappyWan confirmation requires staging Redis")
    if not os.environ.get("KLING45_PILOT_TELEGRAM_ID", "").isdigit():
        raise RuntimeError("HappyWan confirmation requires a staging pilot account")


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


def ledger(ref):
    from billing_db import resolve_billing_user_id, supabase

    uid = resolve_billing_user_id(int(os.environ["KLING45_PILOT_TELEGRAM_ID"]))
    return supabase.table("bot_balance_ledger").select("id,delta_tokens,reason").eq(
        "ref_id", ref).eq("telegram_user_id", uid).execute().data


def settle(ref, refund=False):
    from billing_db import add_tokens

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
    require_staging()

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

    @app.post("/staging/happywan/run/{case}")
    async def start(case: Literal["success", "failure"], body: ConfirmRequest, request: Request):
        owner = pilot(request, write=True)
        # FastAPI's parsed model only sees the last value of a repeated JSON key.
        fields = json.loads(await request.body(), object_pairs_hook=tuple)
        if sum(name == "quote_id" for name, _ in fields) > 1:
            raise HTTPException(422, "Поле quote_id должно быть указано один раз.")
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

async def fixture_video(case):
    """The simulated provider reads the previously accepted robot MP4."""
    if case == "failure":
        return None
    data = await asyncio.to_thread(FIXTURE.read_bytes)
    if data[4:8] != b"ftyp":
        raise ValueError("Invalid HappyWan MP4 fixture")
    return data


async def process_confirmed(redis, job):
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
            data = await fixture_video(job["case"])
        except (OSError, ValueError) as exc:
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
    require_staging()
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


def create_app():
    from app.services.workspace_auth import workspace_user_from_request

    app = FastAPI()
    routes(app, workspace_user_from_request)
    return app


if __name__ == "__main__":
    asyncio.run(consume_confirmed())
