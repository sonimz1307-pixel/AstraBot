"""Real Redis regression tests for Telegram update deduplication (no external APIs)."""
import asyncio
import json
import os
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from redis.asyncio import Redis
import tg_update_queue as queue


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "disposable Redis required")
class TelegramUpdateDedupeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["NABEX_TEST_REDIS_URL"]
        parsed = urlsplit(url)
        if parsed.scheme != "redis" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/15":
            self.fail("Tests require disposable loopback Redis database 15")
        self.redis = Redis.from_url(url, decode_responses=True)
        self.name = "tg_update_dedupe_test_" + uuid4().hex
        self.keys = queue._keys(self.name)
        self.job_id = "tg_update:" + uuid4().hex
        self.marker = queue._completed_key(self.keys, self.job_id)
        self.patcher = patch.object(queue, "get_redis", new=AsyncMock(return_value=self.redis))
        self.patcher.start()

        async def cleanup():
            try:
                await self.redis.delete(*self.keys.values(), self.marker)
            finally:
                await self.redis.aclose()

        self.addCleanup(self.patcher.stop)
        self.addAsyncCleanup(cleanup)
        self.assertTrue(await self.redis.ping())

    async def enqueue(self, text="original"):
        await queue.enqueue_tg_update_job(
            {"job_id": self.job_id, "update": {"message": {"text": text}}},
            queue_name=self.name,
        )

    async def dequeue(self):
        return await queue.dequeue_tg_update_job(queue_name=self.name, timeout_sec=0)

    async def ack(self):
        await queue.ack_tg_update_job(self.job_id, queue_name=self.name)

    async def assert_terminal(self):
        self.assertIsNone(await self.dequeue())
        self.assertEqual(await self.redis.hlen(self.keys["jobs"]), 0)
        self.assertEqual(await self.redis.zcard(self.keys["processing"]), 0)
        self.assertEqual(await self.redis.hlen(self.keys["attempts"]), 0)
        self.assertGreater(await self.redis.ttl(self.marker), 0)

    async def test_duplicate_preserves_original_while_ready_and_processing(self):
        await asyncio.gather(self.enqueue(), self.enqueue())
        await self.enqueue("replacement")
        self.assertEqual(await self.redis.llen(self.keys["ready"]), 1)
        job = await self.dequeue()
        self.assertEqual(job["update"]["message"]["text"], "original")
        await self.enqueue("another replacement")
        stored = json.loads(await self.redis.hget(self.keys["jobs"], self.job_id))
        self.assertEqual(stored["update"]["message"]["text"], "original")
        self.assertIsNone(await self.dequeue())

    async def test_duplicate_after_ack_is_not_requeued(self):
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())
        await self.ack()
        await self.enqueue("replayed")
        await self.assert_terminal()
        self.assertLessEqual(await self.redis.ttl(self.marker), queue._TG_UPDATE_DEDUPE_TTL_SEC)

    async def test_ack_and_duplicate_enqueue_are_atomic(self):
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())
        await asyncio.gather(self.ack(), self.enqueue("replayed"))
        await self.assert_terminal()

    async def test_retry_is_not_marked_completed(self):
        await self.enqueue()
        job = await self.dequeue()
        self.assertEqual(await queue.fail_tg_update_job(job, error="synthetic", max_attempts=2, queue_name=self.name), "retry")
        self.assertFalse(await self.redis.exists(self.marker))
        await self.enqueue("replayed")
        self.assertEqual(await self.redis.llen(self.keys["ready"]), 1)
        retry = await self.dequeue()
        self.assertEqual(retry["_attempt"], 2)
        self.assertEqual(retry["update"]["message"]["text"], "original")
        await self.ack()
        await self.assert_terminal()

    async def test_dead_letter_has_marker_and_redacted_payload(self):
        await self.enqueue("0000 0000 0000 0000")
        job = await self.dequeue()
        self.assertEqual(await queue.fail_tg_update_job(job, error="synthetic", max_attempts=1, queue_name=self.name), "dead")
        await self.enqueue("replayed")
        await self.assert_terminal()
        self.assertEqual(await self.redis.llen(self.keys["dead"]), 1)
        dead = await self.redis.lindex(self.keys["dead"], 0)
        self.assertIn("[REDACTED_CARD]", dead)
        self.assertNotIn("0000 0000 0000 0000", dead)

    async def test_stale_terminal_recovery_suppresses_replay(self):
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())
        await self.redis.zadd(self.keys["processing"], {self.job_id: time.time() - 120})
        result = await queue.requeue_stale_tg_updates(stale_after_sec=60, max_attempts=1, queue_name=self.name)
        self.assertEqual(result["dead"], 1)
        await self.enqueue("replayed")
        await self.assert_terminal()
        self.assertEqual(await self.redis.llen(self.keys["dead"]), 1)

    async def test_orphan_ready_id_does_not_create_completion_marker(self):
        await self.redis.lpush(self.keys["ready"], self.job_id)
        self.assertIsNone(await self.dequeue())
        self.assertFalse(await self.redis.exists(self.marker))
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())


    async def test_stale_recovery_preserves_payload_and_attempt(self):
        await self.enqueue()
        self.assertEqual((await self.dequeue())["_attempt"], 1)
        await self.redis.zadd(self.keys["processing"], {self.job_id: time.time() - 120})
        result = await queue.requeue_stale_tg_updates(stale_after_sec=60, max_attempts=3, queue_name=self.name)
        self.assertEqual(result, {"requeued": 1, "dead": 0})
        self.assertFalse(await self.redis.exists(self.marker))
        self.assertEqual(await self.redis.zcard(self.keys["processing"]), 0)
        self.assertEqual(await self.redis.llen(self.keys["ready"]), 1)
        job = await self.dequeue()
        self.assertEqual(job["_attempt"], 2)
        self.assertEqual(job["update"]["message"]["text"], "original")

    async def test_heartbeat_after_scan_prevents_recovery(self):
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())
        await self.redis.zadd(self.keys["processing"], {self.job_id: time.time() - 120})
        original_scan = self.redis.zrangebyscore

        async def scan_and_heartbeat(*args, **kwargs):
            found = await original_scan(*args, **kwargs)
            self.assertIn(self.job_id, found)
            await queue.heartbeat_tg_update_job(self.job_id, queue_name=self.name)
            return found

        with patch.object(self.redis, "zrangebyscore", side_effect=scan_and_heartbeat):
            result = await queue.requeue_stale_tg_updates(stale_after_sec=60, max_attempts=1, queue_name=self.name)
        self.assertEqual(result, {"requeued": 0, "dead": 0})
        self.assertEqual(await self.redis.zcard(self.keys["processing"]), 1)
        self.assertEqual(await self.redis.llen(self.keys["ready"]), 0)
        self.assertEqual(await self.redis.llen(self.keys["dead"]), 0)
        self.assertFalse(await self.redis.exists(self.marker))

    async def test_concurrent_recovery_does_not_duplicate_ready_job(self):
        await self.enqueue()
        self.assertIsNotNone(await self.dequeue())
        await self.redis.zadd(self.keys["processing"], {self.job_id: time.time() - 120})
        results = await asyncio.gather(*(
            queue.requeue_stale_tg_updates(stale_after_sec=60, max_attempts=3, queue_name=self.name)
            for _ in range(2)
        ))
        self.assertEqual(sum(r["requeued"] for r in results), 1)
        self.assertEqual(await self.redis.llen(self.keys["ready"]), 1)
        self.assertEqual(await self.redis.zcard(self.keys["processing"]), 0)

    async def test_concurrent_terminal_recovery_creates_one_redacted_dead_letter(self):
        await self.enqueue("0000 0000 0000 0000")
        self.assertIsNotNone(await self.dequeue())
        await self.redis.zadd(self.keys["processing"], {self.job_id: time.time() - 120})
        results = await asyncio.gather(*(
            queue.requeue_stale_tg_updates(stale_after_sec=60, max_attempts=1, queue_name=self.name)
            for _ in range(2)
        ))
        self.assertEqual(sum(r["dead"] for r in results), 1)
        self.assertEqual(await self.redis.llen(self.keys["dead"]), 1)
        self.assertIn("[REDACTED_CARD]", await self.redis.lindex(self.keys["dead"], 0))
        await self.assert_terminal()


if __name__ == "__main__":
    unittest.main()
