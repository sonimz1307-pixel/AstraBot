"""Isolated staging entrypoint for the GPT Image 2.6 reliable queue.

While the staging kill switch is on, this process only pings the dedicated
staging Redis and reports queue metadata. It does not dequeue jobs, import
Supabase-backed job processors, or call KIE. Processing requires an explicit
NABEX_STAGING_GENERATION_DISABLED=0 on this worker as well as on the backend.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from redis.exceptions import ResponseError

from queue_redis import _reliable_stream_key, get_redis

IMAGE26_QUEUE = "workspace_gpt_image26"
POLL_INTERVAL_SEC = max(15, int(os.getenv("IMAGE26_STAGING_HEALTH_INTERVAL_SEC", "60") or "60"))


def generation_disabled() -> bool:
    # Fail closed: only an explicit "0"/false value enables the consumer.
    value = os.getenv("NABEX_STAGING_GENERATION_DISABLED", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


async def queue_snapshot(redis_client: Any) -> dict[str, int]:
    stream_key = _reliable_stream_key(IMAGE26_QUEUE)
    entries = int(await redis_client.xlen(stream_key))
    try:
        groups = await redis_client.xinfo_groups(stream_key)
    except ResponseError as exc:
        if "no such key" not in str(exc).lower():
            raise
        groups = []
    pending = sum(int(group.get("pending") or 0) for group in groups)
    return {"entries": entries, "pending": pending}


async def start_consumer_if_enabled(redis_client: Any, runner=None) -> bool:
    await redis_client.ping()
    snapshot = await queue_snapshot(redis_client)
    if generation_disabled():
        print(
            "[image26-staging] Redis connected; "
            f"queue={IMAGE26_QUEUE} entries={snapshot['entries']} "
            f"pending={snapshot['pending']} consumer=disabled",
            flush=True,
        )
        return False

    if runner is not None:
        await runner()
        return True

    # Import Supabase-backed processing code only after the explicit worker-side
    # kill switch has been disabled. This keeps the disabled staging probe read-only.
    from app.services.workspace_worker_jobs import process_workspace_image_job, settle_image26_failure
    from gpt_image_26_queue import image26_worker

    await image26_worker(process_workspace_image_job, settle_failure=settle_image26_failure)
    return True


async def main() -> None:
    redis_client = await get_redis()
    while True:
        started = await start_consumer_if_enabled(redis_client)
        if started:
            return
        await asyncio.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    asyncio.run(main())
