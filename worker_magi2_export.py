"""Consume MAGI-2 4K exports independently of video generation."""

import asyncio
from functools import partial

from redis.exceptions import LockError, RedisError

from magi2_workspace import EXPORT_QUEUE, process_export
from queue_redis import get_redis
from seedance_standard_toapis import consume


async def handle_job(job, _queue_name, *, deliver_telegram):
    if job.get("kind") != "magi2_4k_export":
        raise ValueError("Unexpected job in MAGI-2 export queue")
    deliver = await process_export(job)
    if deliver and job.get("telegram_chat_id") is not None:
        await deliver_telegram(job)


async def renew(lock):
    while True:
        await asyncio.sleep(10)
        await lock.reacquire()


async def consume_exports(deliver_telegram, *, admission=None):
    handler = partial(handle_job, deliver_telegram=deliver_telegram)
    while True:
        try:
            redis = await get_redis(EXPORT_QUEUE)
            # Render can overlap old and new instances during a deploy.
            lock = redis.lock(f"nabex:{EXPORT_QUEUE}:worker:export", timeout=45)
            if await lock.acquire(blocking=False):
                print("MAGI-2 4K export queue active (concurrency=1)", flush=True)
                tasks = {
                    asyncio.create_task(consume(EXPORT_QUEUE, handler, admission=admission)),
                    asyncio.create_task(renew(lock)),
                }
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    try:
                        await lock.release()
                    except LockError:
                        pass
        except RedisError as exc:
            print(f"MAGI-2 4K export worker Redis unavailable: {type(exc).__name__}", flush=True)
        await asyncio.sleep(3)
