"""Exercise the ordinary Seedance worker across process exits on isolated staging."""
import asyncio
import json
import os
import sys
from uuid import UUID
from unittest.mock import patch

import httpx


async def exercise(run, phase):
    from seedance_standard_staging import configure
    configure("srv-d8md6pjtqb8s73bugts0")
    from fast480_stage_transport import install
    from queue_redis import get_redis
    import seedance_standard_toapis as adapter
    import worker_gen as worker
    install()
    redis = await get_redis()
    uid = int(os.environ["KLING45_PILOT_TELEGRAM_ID"])
    key = "nabex:qa:seedance-delivery:" + str(run)
    job_id = "stage-delivery-" + str(run)
    original_send = httpx.AsyncClient.send

    async def observed(client, request, **kw):
        host, method = request.url.host, request.url.path.rsplit("/", 1)[-1]
        if host == "api.toapis.com":
            assert isinstance(client._transport, httpx.MockTransport)
            if request.method == "POST":
                await redis.hincrby(key, "fixture_posts", 1)
        elif host == "api.telegram.org":
            assert method in {"sendMessage", "editMessageMedia", "editMessageText", "editMessageCaption"}
            if method == "sendMessage":
                assert phase == "prepare" and json.loads(request.content)["chat_id"] == uid
                await redis.hincrby(key, "notices", 1)
        elif host != "nabex-backend-stage.onrender.com" or request.method != "GET":
            raise AssertionError("Unexpected staging probe destination")
        response = await original_send(client, request, **kw)
        if host == "api.telegram.org" and method == "editMessageMedia" and response.is_success:
            msg = response.json()["result"]
            assert msg["chat"]["id"] == uid and msg["message_id"] == int(await redis.hget(key, "anchor"))
            media = msg.get("video") or msg.get("animation") or {}
            print("SEEDANCE_MEDIA_REPLY", sorted(msg), media.get("mime_type"), media.get("duration"), flush=True)
            if media:
                assert media["mime_type"] == "video/mp4" and media["duration"] == 4
                await redis.sadd(key + ":video_messages", msg["message_id"])
                await redis.expire(key + ":video_messages", 86400)
        return response

    with patch.object(httpx.AsyncClient, "send", observed):
        if phase == "prepare":
            if await redis.hget(key, "anchor"):
                return
            anchor = await worker.tg_send_message(uid, "⏳ Seedance: отправляю задачу…")
            assert anchor
            await redis.hset(key, "anchor", anchor)
            await redis.expire(key, 86400)
            return
        job = dict(type="seedance_video", job_id=job_id, provider_kind="seedance_kie",
                   chat_id=uid, user_id=uid, seedance_backend="toapis",
                   seedance_model=adapter.STANDARD_1080_MODEL, prompt="nabex fast telegram robot",
                   seedance_progress_id=int(await redis.hget(key, "anchor")),
                   duration=4, aspect_ratio="16:9", charge_tokens=0)
        if phase == "pending":
            with patch.object(adapter, "_wait", side_effect=adapter.ToAPIsPending("fixture pending")):
                try:
                    await worker.handle_job(job)
                except adapter.ToAPIsPending:
                    assert await adapter.recorded_task(job_id)
                    return
            raise AssertionError("Expected pending job")
        if phase == "crash":
            # A resumed diagnostic may already have edited this exact anchor.
            # Vary just its caption so Telegram returns the full Message again.
            async with httpx.AsyncClient(timeout=20) as client:
                await client.post(worker.TG_API + "/editMessageCaption", json={
                    "chat_id": uid, "message_id": job["seedance_progress_id"],
                    "caption": "Проверка восстановления Seedance",
                })
            original_receipt = adapter.delivery_complete
            async def interrupt(job_id, *, mark=False):
                if mark:
                    assert await redis.scard(key + ":video_messages") == 1
                    os._exit(73)  # Telegram accepted the video; receipt is still unwritten.
                return await original_receipt(job_id)
            with patch.object(adapter, "delivery_complete", interrupt):
                await worker.handle_job(job)
            raise AssertionError("Expected worker exit")
        assert phase == "recover" and not await adapter.delivery_complete(job_id)
        await worker.handle_job(job)
        assert await adapter.delivery_complete(job_id)
        await worker.handle_job(job)  # Another queue replay after acknowledgement.
        result = dict(notices=int(await redis.hget(key, "notices")),
                      fixture_posts=int(await redis.hget(key, "fixture_posts")),
                      video_messages=await redis.scard(key + ":video_messages"))
        assert list(result.values()) == [1, 1, 1], result
        print("SEEDANCE_DELIVERY_VERIFIED", json.dumps(result), flush=True)


async def main():
    run = UUID(sys.argv[1])
    if len(sys.argv) == 3:
        return await exercise(run, sys.argv[2])
    for phase in ("prepare", "pending", "crash", "recover"):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-u", "-m",
            "stage_seedance_delivery_probe", str(run), phase)
        if await proc.wait() != (73 if phase == "crash" else 0):
            raise RuntimeError("Staging delivery probe failed during " + phase)


if __name__ == "__main__":
    asyncio.run(main())
