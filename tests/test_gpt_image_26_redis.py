"""Real Redis Streams recovery tests; all provider operations are simulated."""
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import redis.asyncio as redis
import queue_redis as qr
import gpt_image_26_queue as image26


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "isolated test Redis required")
class Image26RedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        await self.redis.ping()
        self.queue = "image26-test-" + uuid4().hex
        self.job = {"job_id": uuid4().hex, "generation_id": uuid4().hex,
                    "kind": "workspace_image_run", "provider": "gpt_image_26"}
        self.stream = qr._reliable_stream_key(self.queue)
        self.group = qr._reliable_group_name(self.queue)
        self.patches = [
            patch.object(qr, "get_redis", return_value=self.redis),
            patch.object(image26, "IMAGE26_QUEUE", self.queue),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        try:
            await self.redis.delete(
                self.stream, qr._queue_key(self.queue),
                qr._reliable_dedupe_key(self.queue, self.job["job_id"]),
                image26.state_key(self.job),
            )
        finally:
            for p in reversed(self.patches):
                p.stop()
            await self.redis.aclose()

    async def dequeue(self, consumer):
        job = await qr.dequeue_reliable_job(queue_name=self.queue, consumer_name=consumer,
                                            timeout_sec=1, stale_after_sec=30)
        self.assertIsNotNone(job)
        return job

    async def recover(self, old):
        # Age the pending entry without sleeping 30 seconds; actual reclaim uses Redis XCLAIM.
        await self.redis.xclaim(self.stream, self.group, "worker-a",
                                min_idle_time=0, message_ids=[old["_reliable_stream_id"]],
                                idle=31000)
        recovered = await self.dequeue("worker-b")
        self.assertEqual(recovered["_reliable_stream_id"], old["_reliable_stream_id"])
        self.assertFalse(await qr.touch_reliable_job(queue_name=self.queue, job=old))
        self.assertTrue(await qr.touch_reliable_job(queue_name=self.queue, job=recovered))
        return recovered

    async def test_duplicate_enqueue_only_one_stream_entry(self):
        await image26.enqueue_image26_job(dict(self.job))
        await image26.enqueue_image26_job(dict(self.job))
        self.assertEqual(await self.redis.xlen(self.stream), 1)
        self.assertEqual(await self.redis.ttl(qr._reliable_dedupe_key(self.queue, self.job["job_id"])), -1)

    async def test_reclaim_saved_task_and_ack(self):
        await image26.enqueue_image26_job(dict(self.job))
        first = await self.dequeue("worker-a")
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("saved-task")
            raise RuntimeError("simulated worker crash")
        with self.assertRaises(RuntimeError):
            await image26.process_image26(first, crash, self.redis)
        recovered = await self.recover(first)
        async def resume(job, **kw):
            self.assertEqual(job["resume_task_id"], "saved-task")
            await kw["on_provider_task_id"]("saved-task")
        self.assertTrue(await image26.process_image26(recovered, resume, self.redis))
        self.assertTrue(await qr.ack_reliable_job(queue_name=self.queue, job=recovered))
        self.assertEqual(await self.redis.xlen(self.stream), 0)
        processor = AsyncMock()
        self.assertTrue(await image26.process_image26(dict(self.job), processor, self.redis))
        processor.assert_not_awaited()

    async def test_reclaim_ambiguous_submission_never_posts(self):
        await image26.enqueue_image26_job(dict(self.job))
        first = await self.dequeue("worker-a")
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            raise RuntimeError("simulated lost response")
        with self.assertRaises(RuntimeError):
            await image26.process_image26(first, crash, self.redis)
        recovered = await self.recover(first)
        processor = AsyncMock()
        self.assertFalse(await image26.process_image26(recovered, processor, self.redis))
        processor.assert_not_awaited()
        self.assertEqual(await self.redis.ttl(image26.state_key(self.job)), -1)
        self.assertEqual(await self.redis.xlen(self.stream), 1)
