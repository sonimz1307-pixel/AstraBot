"""Bounded acceptance run in the two allowlisted Render staging services."""

import asyncio
import hashlib
import io
import os
from uuid import uuid4

import httpx
from PIL import Image
from fastapi import HTTPException
from fastapi.responses import Response

import nano_banana_pro_toapis as adapter
from queue_redis import (ack_reliable_job, dequeue_reliable_job, enqueue_reliable_job,
                         get_redis, _ensure_reliable_group)

PREFIX = "stage:nbp:acceptance:v1"
SIZES = {"1K": 1024, "2K": 2048, "4K": 4096}
CHANNELS = ("site", "telegram")
CASES = (*SIZES, "failure")
API = "srv-d8m6vjjsq97s73a41fhg"
WORKER = "srv-d8md6pjtqb8s73bugts0"
BOOT = uuid4().hex


def guard(service):
    if os.getenv("RENDER_SERVICE_ID") != service or os.getenv("NABEX_STAGE_TOAPIS_STANDARD") != "1":
        raise RuntimeError("Staging only")


def key(channel, case):
    if channel not in CHANNELS or case not in CASES:
        raise ValueError("Unknown fixture")
    return f"{PREFIX}:{channel}:{case}"


def png(size):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), "#197bbd").save(buf, format="PNG")
    return buf.getvalue()


async def enqueue(channel, case):
    return await enqueue_reliable_job({"job_id": key(channel, case), "case": case},
                                      queue_name=f"stage_nbp_{channel}", dedupe_ttl_sec=0)


def routes(app):
    guard(API)

    @app.on_event("startup")
    async def schedule():
        for channel in CHANNELS:
            for case in CASES:
                await enqueue(channel, case)

    @app.get("/staging/nano-pro/results")
    async def results():
        redis = await get_redis()
        return {channel: {"jobs": {case: await redis.hgetall(key(channel, case)) for case in CASES},
                          "test_balance": await redis.get(f"{PREFIX}:{channel}:test-balance")}
                for channel in CHANNELS}

    @app.get("/staging/nano-pro/site/{case}.png")
    async def site_image(case: str):
        if case not in SIZES:
            raise HTTPException(404)
        redis = await get_redis()
        data = await redis.get(key("site", case) + ":png")
        if not data:
            raise HTTPException(404)
        return Response(bytes.fromhex(data), media_type="image/png")


async def process(redis, channel, case):
    state = key(channel, case)
    wallet = f"{PREFIX}:{channel}:test-balance"
    await redis.set(wallet, 20, nx=True)
    size = case if case in SIZES else "2K"
    cost = 2 if size == "4K" else 1
    await redis.eval("""
      if redis.call('HSETNX',KEYS[1],'charged',ARGV[1]) == 1 then
        redis.call('DECRBY',KEYS[2],ARGV[1]) end
      return 1""", 2, state, wallet, cost)
    if await redis.hget(state, "status") in ("delivered", "refunded"):
        return True

    async def mock(request):
        if request.url.host == "fixture.invalid":
            return httpx.Response(200, content=png(SIZES[size]), headers={"Content-Type": "image/png"})
        if request.method == "POST":
            await redis.hincrby(state, "submits", 1)
            return httpx.Response(200, json={"id": hashlib.sha256(state.encode()).hexdigest()})
        result = {"url": f"https://fixture.invalid/{size}.png"}
        return httpx.Response(200, json={"status": "failed"} if case == "failure" else
                              {"status": "completed", "result": {"data": [result]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
        task = await redis.hget(state, "task")
        if not task:
            task = await adapter.submit(client, "fixture", "test image", size, "1:1")
            await redis.hset(state, mapping={"task": task, "boot": BOOT, "status": "accepted"})
        if case == "4K" and await redis.hget(state, "boot") == BOOT:
            return False  # Deliberately leave pending until a replacement worker takes over.
        try:
            result = await adapter.read_result(client, "fixture", task)
        except ValueError:
            if case != "failure":
                raise
            await redis.eval("""
              if redis.call('HSETNX',KEYS[1],'refunded',ARGV[1]) == 1 then
                redis.call('INCRBY',KEYS[2],ARGV[1]) end
              redis.call('HSET',KEYS[1],'status','refunded')
              return 1""", 2, state, wallet, cost)
            return True
        if result != f"https://fixture.invalid/{size}.png":
            raise RuntimeError("Unexpected fixture result")
        download = await client.get(result)
        download.raise_for_status()
        data = download.content
        with Image.open(io.BytesIO(data)) as image:
            if image.size != (SIZES[size], SIZES[size]):
                raise RuntimeError("Unexpected dimensions")
            image.verify()
    if channel == "site":
        await redis.set(state + ":png", data.hex())
    else:
        if not await redis.hsetnx(state, "delivery_started", 1):
            return False  # Unknown Telegram delivery result must not produce a duplicate.
        async with httpx.AsyncClient(timeout=30) as tg:
            reply = await tg.post("https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendDocument",
                                  data={"chat_id": os.environ["KLING45_PILOT_TELEGRAM_ID"],
                                        "caption": f"Nano Banana Pro · {size} · staging"},
                                  files={"document": (f"nano-pro-{size}.png", data, "image/png")})
            payload = reply.json()
            if not payload.get("ok") or payload["result"]["document"]["file_size"] != len(data):
                raise RuntimeError("Telegram did not confirm the document")
    await redis.hset(state, mapping={"status": "delivered", "pixels": SIZES[size],
                                    "sha256": hashlib.sha256(data).hexdigest(),
                                    "restored": int(BOOT != await redis.hget(state, "boot"))})
    return True


async def consume(channel):
    guard(WORKER)
    queue = f"stage_nbp_{channel}"
    redis = await get_redis(queue)
    stream, group = await _ensure_reliable_group(queue)
    # Recover known pending entries from the previous process. Some Redis
    # services do not implement the optional IDLE filter on XPENDING.
    pending = await redis.xpending_range(stream, group, "-", "+", 16)
    for entry in pending:
        rows = await redis.xrange(stream, entry["message_id"], entry["message_id"], count=1)
        if not rows:
            continue
        import json
        job = json.loads(rows[0][1]["payload"])
        case = job["case"]
        if case != "4K" or await redis.hget(key(channel, case), "status") != "accepted":
            continue
        claimed = await redis.xclaim(stream, group, BOOT, 0, [entry["message_id"]])
        if claimed and await process(redis, channel, case):
            job["_reliable_stream_id"] = entry["message_id"]
            await ack_reliable_job(queue_name=queue, job=job)
    while True:
        job = await dequeue_reliable_job(queue_name=queue, consumer_name=BOOT, timeout_sec=2, stale_after_sec=30)
        if job:
            case = job["case"]
            if await process(redis, channel, case):
                if case == "failure":
                    await process(redis, channel, case)  # Replay the same failed job.
                await ack_reliable_job(queue_name=queue, job=job)
