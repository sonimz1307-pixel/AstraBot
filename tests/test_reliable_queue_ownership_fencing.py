"""Ownership-fencing integration tests for reliable Redis Stream jobs.

All Redis operations use an explicitly isolated NABEX_TEST_REDIS_URL.
"""
import os
import unittest
from uuid import uuid4

import redis.asyncio as redis
import queue_redis as qr


TEST_REDIS_URL = os.getenv("NABEX_TEST_REDIS_URL", "").strip()


@unittest.skipUnless(TEST_REDIS_URL, "isolated NABEX_TEST_REDIS_URL is required")
class ReliableQueueOwnershipFencingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = redis.from_url(TEST_REDIS_URL, decode_responses=True)
        await self.redis.ping()
        suffix = uuid4().hex
        self.queue = f"ownership-fence-{suffix}"
        self.job_id = f"job-{suffix}"
        self.stream = qr._reliable_stream_key(self.queue)
        self.group = qr._reliable_group_name(self.queue)
        self.dedupe = qr._reliable_dedupe_key(self.queue, self.job_id)
        self.job = {"job_id": self.job_id, "kind": "synthetic_test"}

    async def asyncTearDown(self):
        try:
            # Close the module-level Redis client used by queue_redis before
            # the IsolatedAsyncioTestCase event loop is torn down.
            await qr._reset_redis_client()
            await self.redis.delete(self.stream, self.dedupe)
        finally:
            await self.redis.aclose()

    async def _enqueue_and_claim(self):
        await qr.enqueue_reliable_job(dict(self.job), queue_name=self.queue)
        old = await qr.dequeue_reliable_job(
            queue_name=self.queue, consumer_name="worker-old",
            timeout_sec=1, stale_after_sec=30,
        )
        self.assertIsNotNone(old)
        new_id = await self.redis.xclaim(
            self.stream, self.group, "worker-new", min_idle_time=0,
            message_ids=[old["_reliable_stream_id"]],
        )
        self.assertEqual(len(new_id), 1)
        new = dict(self.job)
        new["_reliable_stream_id"] = old["_reliable_stream_id"]
        new["_reliable_consumer"] = "worker-new"
        return old, new

    async def test_stale_owner_cannot_ack_reclaimed_job(self):
        old, new = await self._enqueue_and_claim()
        self.assertFalse(await qr.ack_reliable_job(queue_name=self.queue, job=old))
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 1)
        self.assertTrue(await qr.ack_reliable_job(queue_name=self.queue, job=new))
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_stale_owner_cannot_requeue_reclaimed_job(self):
        old, new = await self._enqueue_and_claim()
        self.assertFalse(await qr.requeue_reliable_job(queue_name=self.queue, job=old))
        self.assertEqual(await self.redis.xlen(self.stream), 1)
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 1)
        self.assertTrue(await qr.requeue_reliable_job(queue_name=self.queue, job=new))
        self.assertEqual(await self.redis.xlen(self.stream), 1)
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)

    async def test_ack_requires_stream_consumer_metadata(self):
        await qr.enqueue_reliable_job(dict(self.job), queue_name=self.queue)
        claimed = await qr.dequeue_reliable_job(
            queue_name=self.queue, consumer_name="worker", timeout_sec=1,
            stale_after_sec=30,
        )
        without_consumer = dict(claimed)
        without_consumer.pop("_reliable_consumer", None)
        self.assertFalse(await qr.ack_reliable_job(queue_name=self.queue, job=without_consumer))
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 1)


if __name__ == "__main__":
    unittest.main()
