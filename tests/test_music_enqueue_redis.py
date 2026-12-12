import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import redis.asyncio as redis

import queue_redis as queue


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "isolated test Redis required")
class MusicEnqueueRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        self.addAsyncCleanup(self.redis.aclose)
        self.queue = "music-enqueue-test-" + uuid4().hex
        self.job = {"job_id": uuid4().hex, "type": "music_suno"}
        self.key = queue._queue_key(self.queue)
        self.receipt = f"{self.key}:receipt:{self.job['job_id']}"
        self.addAsyncCleanup(self.remove_test_keys)
        self.enterContext(patch.object(queue, "get_redis", new=AsyncMock(return_value=self.redis)))
        self.enterContext(patch.object(queue, "_reset_redis_client", new_callable=AsyncMock))
        self.enterContext(patch.object(queue, "_REDIS_RECONNECT_SLEEP_SEC", 0))

    async def enqueue(self):
        return await queue.enqueue_job(self.job, self.queue, dedupe_ttl_sec=3600)

    async def remove_test_keys(self):
        await self.redis.delete(self.key, self.receipt)

    async def test_timeout_after_push_does_not_duplicate_job_on_retry(self):
        real_eval = self.redis.eval
        calls = 0

        async def first_reply_is_lost(*args):
            nonlocal calls
            calls += 1
            result = await real_eval(*args)
            if calls == 1:
                raise queue.RedisTimeoutError("fixture lost first response")
            return result

        with (
            patch.object(self.redis, "eval", new=AsyncMock(side_effect=first_reply_is_lost)),
            patch.object(queue, "_REDIS_ENQUEUE_ATTEMPTS", 2),
        ):
            self.assertEqual(await self.enqueue(), self.job["job_id"])
        self.assertEqual(await self.redis.llen(self.key), 1)
        self.assertEqual(await queue.dequeue_job(queue_name=self.queue, timeout_sec=1), self.job)
        await self.enqueue()
        self.assertEqual(await self.redis.llen(self.key), 0)

    async def test_reconciles_job_already_accepted_even_when_retries_are_exhausted(self):
        real_eval = self.redis.eval

        async def only_push_reply_is_lost(script, *args):
            result = await real_eval(script, *args)
            if script == queue._PUSH_LIST_JOB_ONCE:
                raise queue.RedisTimeoutError("fixture lost push response")
            return result

        with (
            patch.object(self.redis, "eval", new=AsyncMock(side_effect=only_push_reply_is_lost)),
            patch.object(queue, "_REDIS_ENQUEUE_ATTEMPTS", 1),
        ):
            self.assertEqual(await self.enqueue(), self.job["job_id"])
        self.assertEqual(await self.redis.llen(self.key), 1)

    async def test_absent_submission_is_cancelled_before_negative_confirmation(self):
        real_eval = self.redis.eval

        async def push_does_not_reach_redis(script, *args):
            if script == queue._PUSH_LIST_JOB_ONCE:
                raise queue.RedisTimeoutError("fixture command did not arrive")
            return await real_eval(script, *args)

        with (
            patch.object(self.redis, "eval", new=AsyncMock(side_effect=push_does_not_reach_redis)),
            patch.object(queue, "_REDIS_ENQUEUE_ATTEMPTS", 1),
        ):
            with self.assertRaisesRegex(RuntimeError, "did not enqueue"):
                await self.enqueue()
        self.assertEqual(await self.redis.get(self.receipt), "cancelled")
        with self.assertRaisesRegex(RuntimeError, "was cancelled"):
            await self.enqueue()
        self.assertEqual(await self.redis.llen(self.key), 0)

    async def test_unknown_status_is_reported_when_confirmation_is_unavailable(self):
        with (
            patch.object(self.redis, "eval", new=AsyncMock(side_effect=queue.RedisTimeoutError)),
            patch.object(queue, "_REDIS_ENQUEUE_ATTEMPTS", 1),
        ):
            with self.assertRaises(queue.QueueEnqueueUnconfirmed) as failure:
                await self.enqueue()
        self.assertEqual(failure.exception.job_id, self.job["job_id"])

    async def test_rejected_push_does_not_leave_an_acceptance_receipt(self):
        await self.redis.set(self.key, "fixture-not-a-list")
        with self.assertRaises(queue.RedisError):
            await self.enqueue()
        self.assertIsNone(await self.redis.get(self.receipt))
