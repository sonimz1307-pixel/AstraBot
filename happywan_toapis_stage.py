"""HappyWan Standard acceptance in the two isolated Render staging services."""
import asyncio
import hashlib
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from nano_pro_stage import API, WORKER, guard
from queue_redis import ack_reliable_job, dequeue_reliable_job, enqueue_reliable_job, get_redis
from billing_db import add_tokens, resolve_billing_user_id, supabase

QUEUE = "stage_happywan_toapis_ui_v2"
ENDPOINT = "https://api.toapis.com/v1/videos/generations"
BASE = "https://nabex-backend-stage.onrender.com"
FIXTURE = "/staging/fixtures/robot-stage25-720p.mp4"
CASES = ("success", "failure")
CHANNELS = ("site", "telegram")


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
    amount = 1 if refund else -1
    reason = "happywan_video_refund" if refund else "happywan_video"
    op = str(uuid5(NAMESPACE_URL, ref + "/" + reason))
    def verified(rows):
        return [r["delta_tokens"] for r in rows if r["reason"] == reason and r["id"] == op] == [amount]
    rows = ledger(ref)
    if verified(rows):
        return
    if refund and not any(r["delta_tokens"] == -1 and r["reason"] == "happywan_video" for r in rows):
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

    @app.get("/staging/happywan", response_class=HTMLResponse)
    async def studio():
        return """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>HappyWan Standard · staging</title><h1>HappyWan Standard · staging</h1>
<form method="post" action="/staging/happywan/run/failure"><button>Проверить возврат HappyWan</button></form>
<form method="post" action="/staging/happywan/run/success"><button>Создать видео с роботом HappyWan</button></form>
<p role="status"></p><video controls playsinline preload="none" style="max-width:100%" src="/staging/happywan/result.mp4"></video>
<script>
document.addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target;
  const button = form.querySelector('button');
  const status = document.querySelector('[role=status]');
  button.disabled = true;
  status.textContent = 'Отправляем заявку…';
  try {
    const response = await fetch(form.action, {method:'POST', credentials:'same-origin'});
    const job = await response.json();
    if (!response.ok || !job.id) throw Error('Заявка не принята (HTTP '+response.status+').');
    status.textContent = 'Заявка принята: '+job.id;
    if (form.action.endsWith('/success')) {
      const video = document.querySelector('video');
      for (let attempt = 0; attempt < 45; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 2000));
        const ready = await fetch('/staging/happywan/ready', {cache:'no-store'});
        if (ready.ok && (await ready.json()).ready) {
          video.load();
          status.textContent = 'MP4 готов: '+job.id;
          return;
        }
      }
      status.textContent = 'Видео ещё обрабатывается: '+job.id;
    }
  } catch (error) { status.textContent = error.message; }
  finally { button.disabled = false; }
});
</script></html>"""

    @app.get("/staging/happywan/ready")
    async def ready():
        redis = await get_redis(QUEUE)
        return {"ready": bool(await redis.exists(QUEUE + ":video"))}

    @app.post("/staging/happywan/run/{case}")
    async def start(case: str, request: Request):
        user = authenticate(request)
        if request.headers.get("origin") != BASE or str((user or {}).get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
            raise HTTPException(403)
        if case not in CASES:
            raise HTTPException(404)
        return {"id": await enqueue("site", case)}

    @app.get("/staging/happywan/result.mp4")
    async def video():
        redis = await get_redis(QUEUE)
        data = await redis.get(QUEUE + ":video")
        if not data:
            raise HTTPException(404)
        return Response(bytes.fromhex(data), media_type="video/mp4")


async def process(redis, channel, case):
    ref = identity(channel, case)
    state = QUEUE + ":" + ref
    if await redis.hget(state, "status") in ("refunded", "delivered"):
        return
    await asyncio.to_thread(settle, ref)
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
        await asyncio.to_thread(settle, ref, True)
        await asyncio.to_thread(settle, ref, True)
        rows = await asyncio.to_thread(ledger, ref)
        if sorted(row["delta_tokens"] for row in rows) != [-1, 1]:
            raise RuntimeError("Duplicate or missing ledger operation")
        await redis.hset(state, mapping={"status":"refunded"})
        print(f"HAPPYWAN_ACCEPT {channel} failure debit=1 refunds=1 net=0", flush=True)
        return
    url = result["result"]["data"][0]["url"]
    if result["status"] != "completed" or url != BASE + FIXTURE:
        raise RuntimeError("Unexpected provider media")
    async with httpx.AsyncClient(timeout=45) as http:
        data = (await http.get(url)).raise_for_status().content
        if data[4:8] != b"ftyp":
            raise ValueError("Invalid MP4")
        if channel == "site":
            await redis.set(QUEUE + ":video", data.hex())
        else:
            if not await redis.hsetnx(state, "sending", 1):
                raise RuntimeError("Telegram delivery already attempted")
            send = await http.post("https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendVideo",
                                   data={"chat_id":os.environ["KLING45_PILOT_TELEGRAM_ID"],"caption":"HappyWan Standard · staging · заглушка"},
                                   files={"video":("happywan.mp4",data,"video/mp4")})
            reply = send.json()
            if not reply.get("ok") or reply["result"]["video"]["file_size"] != len(data):
                raise RuntimeError("Telegram delivery not confirmed")
            await redis.hset(state, "message", reply["result"]["message_id"])
    await redis.hset(state, mapping={"status":"delivered","sha256":hashlib.sha256(data).hexdigest()})
    print(f"HAPPYWAN_ACCEPT {channel} delivered bytes={len(data)} sha256={hashlib.sha256(data).hexdigest()}",flush=True)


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
