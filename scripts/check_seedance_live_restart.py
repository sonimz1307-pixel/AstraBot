"""Run in two separate processes against an isolated staging environment."""

import argparse
import asyncio
import json
import os
from urllib.parse import urlsplit


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("stage", "recover"))
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--redis-host", required=True)
    parser.add_argument("--bot-id", required=True, type=int)
    parser.add_argument("--chat-id", required=True, type=int)
    parser.add_argument("--task-id", required=True)
    args = parser.parse_args()
    if not args.run_id.isascii() or not args.run_id.isalnum():
        parser.error("Use a unique alphanumeric run ID")
    redis_url = os.environ["REDIS_URL"]
    if urlsplit(redis_url).hostname != args.redis_host:
        parser.error("REDIS_URL does not match the verified staging host")
    os.environ["GEN_QUEUE_NAME"] = f"seedance_smoke_{args.run_id}"

    import httpx
    import worker_gen

    async with httpx.AsyncClient(timeout=15) as client:
        async def telegram(method, data=None):
            response = await client.post(f"{worker_gen.TG_API}/{method}", json=data)
            body = response.json()
            if not response.is_success or not body.get("ok"):
                description = body.get("description", "No description")
                raise RuntimeError(f"Telegram {method} failed (HTTP {response.status_code}): {description}")
            return body["result"]

        bot = await telegram("getMe")
        if bot["id"] != args.bot_id:
            raise RuntimeError("Telegram bot differs from the verified staging bot")
        print(f"Verified staging bot @{bot['username']}", flush=True)
        chat = await telegram("getChat", {"chat_id": args.chat_id})
        if chat["id"] != args.chat_id:
            raise RuntimeError("Telegram chat differs from the approved target")

    redis = await worker_gen.get_redis(queue_name=worker_gen.GEN_QUEUE_NAME)
    key = f"{worker_gen._seedance_recovery_prefix()}{args.task_id}"
    pending = json.dumps({"task_id": args.task_id, "chat_id": args.chat_id})
    if args.step == "stage":
        if not await redis.set(key, pending, nx=True, ex=900):
            raise RuntimeError("Checkpoint already exists; use a fresh run ID")
        print(f"Checkpoint saved by PID {os.getpid()} for @{bot['username']}")
        return

    if await redis.get(key) != pending:
        raise RuntimeError("Expected staging checkpoint is missing or changed")
    delivered_video = False
    fallback_used = False
    send_video = worker_gen.tg_send_video_from_url
    send_message = worker_gen.tg_send_message

    async def observe_link(*positional, **keyword):
        nonlocal fallback_used
        fallback_used = True
        return await send_message(*positional, **keyword)

    async def observe_video(*positional, **keyword):
        nonlocal delivered_video
        await send_video(*positional, **keyword)
        delivered_video = not fallback_used

    worker_gen.tg_send_video_from_url = observe_video
    worker_gen.tg_send_message = observe_link
    await worker_gen.recover_seedance_deliveries()
    if not delivered_video or await redis.exists(key):
        raise RuntimeError("Video delivery with checkpoint acknowledgement was not confirmed")
    print(f"Telegram video delivered by PID {os.getpid()} via @{bot['username']}")


if __name__ == "__main__":
    asyncio.run(main())
