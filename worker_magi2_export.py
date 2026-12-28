"""Run one MAGI-2 4K export at a time on a dedicated Render worker."""

import asyncio
import os
import shutil
import signal
from functools import partial

from redis.exceptions import LockError, RedisError

from magi2_workspace import EXPORT_QUEUE, process_export
from queue_redis import get_redis
from seedance_standard_toapis import consume


async def handle_job(job, _queue_name, *, deliver_telegram=None):
    if job.get("kind") != "magi2_4k_export":
        raise ValueError("Unexpected job in MAGI-2 export queue")
    deliver = await process_export(job)
    if deliver and job.get("telegram_chat_id") is not None:
        if deliver_telegram is None:
            from worker_gen import _deliver_magi2_telegram as deliver_telegram

        await deliver_telegram(job)


async def renew(lock):
    while True:
        await asyncio.sleep(10)
        await lock.reacquire()


async def run_export(deliver_telegram):
    await consume(EXPORT_QUEUE, partial(handle_job, deliver_telegram=deliver_telegram))


async def run(stopping, generation_worker=None, deliver_telegram=None):
    while not stopping.is_set():
        try:
            redis = await get_redis(EXPORT_QUEUE)
            # Render can overlap old and new instances during a deploy.
            roles = [("export", partial(run_export, deliver_telegram))]
            if generation_worker is not None:
                roles.insert(0, ("generation", generation_worker))
            for role, worker in roles:
                lock = redis.lock(f"nabex:{EXPORT_QUEUE}:worker:{role}", timeout=45)
                if not await lock.acquire(blocking=False):
                    continue
                print(f"MAGI-2 worker role active: {role}", flush=True)
                tasks = {
                    asyncio.create_task(worker()),
                    asyncio.create_task(renew(lock)),
                    asyncio.create_task(stopping.wait()),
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
                break
        except RedisError as exc:
            print(f"MAGI-2 4K export worker Redis unavailable: {type(exc).__name__}", flush=True)
        if not stopping.is_set():
            try:
                await asyncio.wait_for(stopping.wait(), timeout=3)
            except asyncio.TimeoutError:
                pass


async def main(generation_worker=None, deliver_telegram=None):
    required = ("REDIS_URL", "SUPABASE_URL", "SUPABASE_SERVICE_KEY", "TOAPIS_MAGI2_KEY", "TELEGRAM_BOT_TOKEN")
    missing = [key for key in required if not os.getenv(key, "").strip()]
    missing.extend(binary for binary in ("ffmpeg", "ffprobe") if not shutil.which(binary))
    if missing:
        raise SystemExit("MAGI-2 export worker missing: " + ", ".join(missing))
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    await run(stopping, generation_worker, deliver_telegram)


if __name__ == "__main__":
    asyncio.run(main())
