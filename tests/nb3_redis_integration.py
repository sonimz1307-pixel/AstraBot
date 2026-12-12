"""Run with PYTHONPATH=. against disposable CI Redis only."""
import asyncio
import json
import os
from unittest.mock import AsyncMock

from test_nano_banana_3_usage import JOB, TASK, Analytics, Ledger, ledger_row
from nano_banana_3_kie import NanoBanana3PendingError
from nano_banana_3_queue import NB3_QUEUE, enqueue_nb3_job, process_nb3, state_key
from nano_banana_3_usage import normalize_usage, ingest_nano_banana_3_analytics
from queue_redis import get_redis, dequeue_reliable_job, ack_reliable_job


async def main():
    if os.environ.get("REDIS_URL") != "redis://127.0.0.1:6379/15":
        raise RuntimeError("Disposable Redis required")
    redis = await get_redis()
    job = dict(JOB, job_id=JOB["generation_id"], kind="workspace_image_run")
    job.pop("resume_task_id")
    await enqueue_nb3_job(job)
    await enqueue_nb3_job(job)
    queued = await dequeue_reliable_job(queue_name=NB3_QUEUE, consumer_name="first", timeout_sec=2)
    assert queued["job_id"] == job["job_id"]
    key = state_key(job)
    usage_key = "astrabot:nb3:provider_usage:" + job["generation_id"]

    async def interrupted(item, **hooks):
        await hooks["before_provider_submit"]()
        await hooks["on_provider_task_id"](TASK["taskId"])
        await hooks["on_provider_task_complete"]({"provider_task_id": "unrelated"})

    try:
        await process_nb3(queued, interrupted, redis)
    except NanoBanana3PendingError:
        assert await redis.get(usage_key) is None
        assert await redis.get(key) == "task:" + TASK["taskId"]
    else:
        raise AssertionError("Mismatched task accepted")

    async def resumed(item, **hooks):
        assert item["resume_task_id"] == TASK["taskId"]
        usage = normalize_usage(TASK, expected_task_id=item["resume_task_id"], resolution=item["resolution"])
        await hooks["on_provider_task_complete"](usage)

    assert await process_nb3(queued, resumed, redis)
    assert await redis.get(key) == "terminal"
    duplicate = AsyncMock()
    assert await process_nb3(queued, duplicate, redis)
    duplicate.assert_not_awaited()
    assert await ack_reliable_job(queue_name=NB3_QUEUE, job=queued)
    assert not await dequeue_reliable_job(queue_name=NB3_QUEUE, consumer_name="second", timeout_sec=1)
    usage = json.loads(await redis.get(usage_key))
    analytics = Analytics()
    result = ingest_nano_banana_3_analytics(analytics, Ledger([ledger_row()]), job=queued, usage=usage)
    assert len(analytics.calls) == 2
    assert result["usage_quantity"] == "4.5" and result["usage_unit"] == "kie_credit"
    assert result["provider_cost_rub"] is None
    await redis.aclose()
    print("Redis dedupe, saved task recovery, task mismatch, terminal replay, mocked analytics: 4.5 kie_credit")


if __name__ == "__main__":
    asyncio.run(main())
