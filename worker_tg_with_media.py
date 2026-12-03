"""Run the Telegram and SiteMedia workers as independent processes on Render."""

import asyncio
import os
import signal
import sys
from pathlib import Path


ENTRYPOINT = Path(__file__).resolve()
OVERRIDE_PREFIX = "SITE_MEDIA_ENV_"


def child_environments(environ):
    telegram = {
        key: value for key, value in environ.items()
        if not key.startswith(OVERRIDE_PREFIX) and key != "SITE_MEDIA_UNSET"
    }
    media = telegram.copy()
    for key in environ.get("SITE_MEDIA_UNSET", "").split():
        media.pop(key, None)
    for key, value in environ.items():
        if key.startswith(OVERRIDE_PREFIX):
            media[key.removeprefix(OVERRIDE_PREFIX)] = value
    return telegram, media


async def run_child(command, env):
    spawning = asyncio.create_task(
        asyncio.create_subprocess_exec(sys.executable, "-u", *command, env=env)
    )
    try:
        child = await asyncio.shield(spawning)
        return await child.wait()
    finally:
        child = await spawning
        if child.returncode is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass
            await child.wait()


async def supervise(label, command, env):
    while True:
        try:
            status = await run_child(command, env)
            print(f"[webhok2] {label} exited with status {status}, restarting in 10s", flush=True)
        except OSError as exc:
            print(f"[webhok2] could not launch {label}: {type(exc).__name__}", flush=True)
        await asyncio.sleep(10)


async def run_both():
    telegram, media = child_environments(os.environ)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    tasks = [
        asyncio.create_task(supervise("telegram", [ENTRYPOINT, "telegram"], telegram)),
        asyncio.create_task(supervise("media", [ENTRYPOINT, "media"], media)),
    ]
    try:
        await stop.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def placement_key():
    from queue_redis import _queue_key

    return _queue_key("site_media_placement")


def check_database():
    from billing_db import supabase

    supabase.table("workspace_video_generations").select("id").limit(1).execute()


async def place_media(*, activate=False):
    from queue_redis import get_redis

    service_id = os.environ["RENDER_SERVICE_ID"]
    redis = await get_redis()
    key = placement_key()
    await redis.ping()
    await asyncio.to_thread(check_database)
    if activate:
        await redis.set(key, service_id, nx=True)
        if await redis.get(key) != service_id:
            raise RuntimeError("another service owns SiteMedia")
        print("MEDIA_PLACEMENT_SAVED", flush=True)
        return

    # Keep accepting Telegram updates while the old media worker drains.
    print("[webhok2] media readiness OK: Supabase and Redis", flush=True)
    while await redis.get(key) != service_id:
        await asyncio.sleep(3)

    # A Render rolling deploy briefly runs two instances of the same service.
    # Hold the lease in this process, independently of blocking media handlers.
    # The child has its own process and consumes the original queues unchanged.
    # A terminating instance has up to 300 seconds to drain static-list jobs.
    lock = redis.lock(key + ":lease", timeout=360, blocking_timeout=5)
    while not await lock.acquire():
        if await redis.get(key) != service_id:
            return
    try:
        if await redis.get(key) != service_id:
            return
        await asyncio.to_thread(check_database)
        print("[webhok2] media lease acquired, starting SiteMedia", flush=True)
        child = asyncio.create_task(run_child([ENTRYPOINT, "consume"], os.environ))
        try:
            while True:
                done, _ = await asyncio.wait({child}, timeout=15)
                if done:
                    return child.result()
                await lock.reacquire()
        finally:
            child.cancel()
            await asyncio.gather(child, return_exceptions=True)
    finally:
        await lock.release()


async def media_command(activate=False):
    # Forward Render's stop to the workspace worker before releasing its lease.
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, task.cancel)
    try:
        return await place_media(activate=activate)
    except asyncio.CancelledError:
        return 0
    except Exception as exc:
        print(f"[webhok2] media check or lease failed: {type(exc).__name__}", flush=True)
        return 1


async def run_worker_until_stopped(worker):
    stopping = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.set)
    await worker(stopping)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["telegram"]:
        from worker_tg_update import main_loop

        asyncio.run(run_worker_until_stopped(main_loop))
        sys.exit(0)
    if args == ["consume"]:
        from worker_workspace_media import main

        asyncio.run(run_worker_until_stopped(main))
        sys.exit(0)
    if args == ["activate"]:
        # The Shell gets the service's environment, including private overrides.
        if not any(key.startswith(OVERRIDE_PREFIX) for key in os.environ):
            raise SystemExit("Run activate in the combined worker's Render Shell.")
        _, media_env = child_environments(os.environ)
        os.environ.clear()
        os.environ.update(media_env)
        raise SystemExit(asyncio.run(media_command(activate=True)))
    if args == ["media"]:
        raise SystemExit(asyncio.run(media_command()))
    if args:
        raise SystemExit("usage: python worker_tg_with_media.py [activate]")
    asyncio.run(run_both())
