"""Exercise the SiteMedia consumer with an active in-memory handler and isolated Redis."""
import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from queue_intake_buffer import pause_ingress, resume_ingress
from queue_redis import _queue_key, _reset_redis_client, enqueue_job, get_redis
import worker_workspace_media as media
from worker_memory_status import memory_status, read_status


@unittest.skipUnless(os.environ.get("REDIS_QUEUE_PREFIX") == "nabex:intake:staging"
                     and os.environ.get("REDIS_URL", "").startswith("redis://127.0.0.1:"),
                     "requires disposable staging Redis")
class SiteMediaDrain(unittest.IsolatedAsyncioTestCase):
    async def test_active_handler_finishes_before_replacement(self):
        q = "media-drain-" + uuid4().hex
        redis = await get_redis()
        key = _queue_key(q)
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Queue()
        seen = []

        async def handle(job):
            seen.append(job["job_id"])
            if job["job_id"] == "active":
                started.set()
                await release.wait()
            await finished.put(job["job_id"])

        async def stop(task):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        socket = await self.enterAsyncContext(memory_status("sitemedia"))
        with patch.object(media, "_handle", side_effect=handle):
            async with asyncio.timeout(20):
                worker = asyncio.create_task(media._consume_queue(q, "media"))
                try:
                    await enqueue_job({"job_id": "active"}, q)
                    await started.wait()
                    ticket = await pause_ingress(redis, key, "list")
                    await enqueue_job({"job_id": "held"}, q)
                    self.assertEqual(await redis.llen(key), 0)
                    self.assertEqual((await read_status(socket))["by_queue"], {"media": 1})
                    self.assertEqual(await redis.llen(key + ":intake-held"), 1)
                    self.assertTrue(finished.empty())
                    release.set()
                    self.assertEqual(await finished.get(), "active")
                    self.assertEqual((await read_status(socket))["legacy_inflight"], 0)
                finally:
                    await stop(worker)
                worker = asyncio.create_task(media._consume_queue(q, "media"))
                try:
                    await resume_ingress(redis, key, ticket)
                    self.assertEqual(await finished.get(), "held")
                    self.assertEqual(seen, ["active", "held"])
                    self.assertEqual(await redis.llen(key), 0)
                    self.assertFalse(await redis.exists(key + ":intake-held"))
                finally:
                    await stop(worker)
                    await _reset_redis_client()
