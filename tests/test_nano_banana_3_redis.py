"""Real Redis Streams recovery tests; all provider operations are simulated."""
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import redis.asyncio as redis
import queue_redis as qr
import nano_banana_3_queue as nb3


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "isolated test Redis required")
class NanoBanana3RedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        await self.redis.ping()
        self.queue = "nb3-test-" + uuid4().hex
        generation_id = uuid4().hex
        self.job = {"job_id": generation_id, "generation_id": generation_id,
                    "kind": "workspace_image_run", "provider": "nano_banana_3"}
        self.stream = qr._reliable_stream_key(self.queue)
        self.group = qr._reliable_group_name(self.queue)
        self.patches = [
            patch.object(qr, "get_redis", return_value=self.redis),
            patch.object(nb3, "NB3_QUEUE", self.queue),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        try:
            await self.redis.delete(
                self.stream, qr._queue_key(self.queue),
                qr._reliable_dedupe_key(self.queue, self.job["job_id"]),
                nb3.state_key(self.job),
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
        await nb3.enqueue_nb3_job(dict(self.job))
        await nb3.enqueue_nb3_job(dict(self.job))
        self.assertEqual(await self.redis.xlen(self.stream), 1)
        self.assertEqual(await self.redis.ttl(qr._reliable_dedupe_key(self.queue, self.job["job_id"])), -1)

    async def test_reclaim_saved_task_and_ack(self):
        await nb3.enqueue_nb3_job(dict(self.job))
        first = await self.dequeue("worker-a")
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("saved-task")
            raise RuntimeError("simulated worker crash")
        with self.assertRaises(RuntimeError):
            await nb3.process_nb3(first, crash, self.redis)
        recovered = await self.recover(first)
        async def resume(job, **kw):
            self.assertEqual(job["resume_task_id"], "saved-task")
            await kw["on_provider_task_id"]("saved-task")
        self.assertTrue(await nb3.process_nb3(recovered, resume, self.redis))
        self.assertTrue(await qr.ack_reliable_job(queue_name=self.queue, job=recovered))
        self.assertEqual(await self.redis.xlen(self.stream), 0)
        processor = AsyncMock()
        self.assertTrue(await nb3.process_nb3(dict(self.job), processor, self.redis))
        processor.assert_not_awaited()

    async def test_reclaim_ambiguous_submission_never_posts(self):
        await nb3.enqueue_nb3_job(dict(self.job))
        first = await self.dequeue("worker-a")
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            raise RuntimeError("simulated lost response")
        with self.assertRaises(RuntimeError):
            await nb3.process_nb3(first, crash, self.redis)
        recovered = await self.recover(first)
        processor = AsyncMock()
        self.assertFalse(await nb3.process_nb3(recovered, processor, self.redis))
        processor.assert_not_awaited()
        self.assertEqual(await self.redis.ttl(nb3.state_key(self.job)), -1)
        self.assertEqual(await self.redis.xlen(self.stream), 1)
