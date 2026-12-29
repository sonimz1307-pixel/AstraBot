import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4


@unittest.skipUnless(os.getenv("GEN_DRAIN_STAGING_REDIS_URL"), "Requires isolated staging Redis")
class GenWorkerDrainStagingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis
        from gen_queue_control import GenQueueControl

        # Only a loopback Redis service is permitted. Each test uses unique keys.
        url = os.environ["GEN_DRAIN_STAGING_REDIS_URL"]
        self.assertIn(urlsplit(url).hostname, {"localhost", "127.0.0.1", "::1"})
        self.redis = Redis.from_url(url, decode_responses=True)
        self.addAsyncCleanup(self.redis.aclose)
        self.queue_name = f"gen_staging_{uuid4().hex}"
        self.control = GenQueueControl(self.redis, self.queue_name)
        self.addAsyncCleanup(self.cleanup_keys)

    async def cleanup_keys(self):
        keys = [key async for key in self.redis.scan_iter(match=f"{self.control.queue_key}*")]
        if keys:
            await self.redis.delete(*keys)

    async def until(self, predicate):
        async with asyncio.timeout(8):
            while True:
                state = await self.control.status()
                if predicate(state):
                    return state
                await asyncio.sleep(0.05)

    async def push(self, job_id):
        await self.redis.rpush(self.control.queue_key, json.dumps({"job_id": job_id}))

    async def test_atomic_pause_is_queue_local_and_a_stale_token_cannot_resume(self):
        from gen_queue_control import GenQueueControl

        other = GenQueueControl(self.redis, f"{self.queue_name}_other")
        await self.push("first")
        await self.redis.rpush(other.queue_key, json.dumps({"job_id": "other"}))
        token = await self.control.pause()
        self.assertEqual(await self.control.pause(), token)
        self.assertEqual(await self.control.pop(), (token, None))
        self.assertEqual(await other.pop(), (None, {"job_id": "other"}))
        with self.assertRaises(TimeoutError):
            await self.control.wait(token, 1, 0.15)
        self.assertTrue(await self.control.resume(token))
        next_token = await self.control.pause()
        self.assertNotEqual(token, next_token)
        self.assertFalse(await self.control.resume(token))
        self.assertTrue(await self.control.resume(next_token))
        self.assertEqual(await self.control.pop(), (None, {"job_id": "first"}))

    async def test_worker_drains_active_jobs_and_stays_paused_after_restart(self):
        import worker_gen

        jobs_finish = asyncio.Event()
        recovery_finish = asyncio.Event()
        completed = []

        async def handle(job):
            await jobs_finish.wait()
            completed.append(job["job_id"])

        async def stop(task):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        await self.push("one")
        await self.push("two")
        with (
            patch.object(worker_gen, "GEN_QUEUE_NAME", self.queue_name),
            patch.object(worker_gen, "MAX_CONCURRENCY", 2),
            patch.object(worker_gen, "get_redis", AsyncMock(return_value=self.redis)),
            patch.object(worker_gen, "handle_job", side_effect=handle),
            patch.object(worker_gen, "recover_seedance_deliveries", side_effect=recovery_finish.wait) as recovery,
        ):
            worker = asyncio.create_task(worker_gen.run_generation_worker())
            self.addAsyncCleanup(stop, worker)
            await self.until(lambda s: any(w["active_jobs"] == 2 and w["recovery_active"] for w in s["workers"].values()))
            pause_id = await self.control.pause()
            await self.push("held")
            with self.assertRaises(TimeoutError):
                await self.control.wait(pause_id, 1, 0.15)

            jobs_finish.set()
            await self.until(lambda s: any(w["active_jobs"] == 0 and w["recovery_active"] for w in s["workers"].values()))
            with self.assertRaises(TimeoutError):
                await self.control.wait(pause_id, 1, 0.15)
            recovery_finish.set()
            drained = await self.control.wait(pause_id, 1, 8)
            self.assertEqual(drained["queued"], 1)
            self.assertCountEqual(completed, ["one", "two"])
            with self.assertRaises(TimeoutError):
                await self.control.wait(pause_id, 1, 0.15, require_empty=True)
            await stop(worker)

            restarted = asyncio.create_task(worker_gen.run_generation_worker())
            self.addAsyncCleanup(stop, restarted)
            await self.until(lambda s: any(
                key not in drained["workers"] and entry["pause_id"] == pause_id
                for key, entry in s["workers"].items()
            ))
            self.assertEqual((await self.control.status())["queued"], 1)
            recovery.assert_awaited_once()
            self.assertTrue(await self.control.resume(pause_id))
            async with asyncio.timeout(5):
                while "held" not in completed:
                    await asyncio.sleep(0.05)
            self.assertEqual((await self.control.status())["queued"], 0)

    async def test_toapis_queues_share_gen_capacity_and_pause(self):
        import queue_redis
        import seedance_standard_toapis as toapis
        import worker_gen

        web_queue = self.queue_name + "-web"
        telegram_queue = self.queue_name + "-telegram"
        legacy_started, legacy_finish = asyncio.Event(), asyncio.Event()
        web_started, web_finish = asyncio.Event(), asyncio.Event()
        telegram_finished = asyncio.Event()

        async def handle_legacy(job):
            self.assertEqual(job["job_id"], "legacy")
            legacy_started.set()
            await legacy_finish.wait()

        async def handle_toapis(job, queue_name):
            if queue_name == web_queue:
                self.assertEqual(job["job_id"], "web")
                web_started.set()
                await web_finish.wait()
            else:
                self.assertEqual((job["job_id"], queue_name), ("telegram", telegram_queue))
                telegram_finished.set()

        await self.push("legacy")
        with (
            patch.dict(os.environ, {"TOAPIS_SEEDANCE_KEY": "fixture-no-provider-calls"}),
            patch.object(toapis, "WEB_QUEUE", web_queue),
            patch.object(toapis, "TELEGRAM_QUEUE", telegram_queue),
            patch.object(worker_gen, "GEN_QUEUE_NAME", self.queue_name),
            patch.object(worker_gen, "MAX_CONCURRENCY", 1),
            patch.object(queue_redis, "get_redis", AsyncMock(return_value=self.redis)),
            patch.object(worker_gen, "get_redis", AsyncMock(return_value=self.redis)),
            patch.object(worker_gen, "handle_job", side_effect=handle_legacy),
            patch.object(worker_gen, "_handle_toapis_job", side_effect=handle_toapis),
            patch.object(worker_gen, "recover_seedance_deliveries", new_callable=AsyncMock),
        ):
            worker = asyncio.create_task(worker_gen.run_generation_worker())
            try:
                await asyncio.wait_for(legacy_started.wait(), timeout=8)
                await queue_redis.enqueue_reliable_job({"job_id": "web"}, queue_name=web_queue)
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(web_started.wait(), timeout=1.2)
                legacy_finish.set()
                await asyncio.wait_for(web_started.wait(), timeout=8)
                pause_id = await self.control.pause()
                await queue_redis.enqueue_reliable_job({"job_id": "telegram"}, queue_name=telegram_queue)
                with self.assertRaises(TimeoutError):
                    await self.control.wait(pause_id, 1, 0.15)
                web_finish.set()
                await self.control.wait(pause_id, 1, 8)
                telegram_stream = queue_redis._reliable_stream_key(telegram_queue)
                self.assertEqual(await self.redis.xlen(telegram_stream), 1)
                self.assertFalse(telegram_finished.is_set())
                self.assertTrue(await self.control.resume(pause_id))
                await asyncio.wait_for(telegram_finished.wait(), timeout=8)
                async with asyncio.timeout(5):
                    while await self.redis.xlen(telegram_stream):
                        await asyncio.sleep(0.05)
            finally:
                legacy_finish.set()
                web_finish.set()
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                for queue, name in ((web_queue, "web"), (telegram_queue, "telegram")):
                    await self.redis.delete(
                        queue_redis._reliable_stream_key(queue),
                        queue_redis._reliable_dedupe_key(queue, name),
                    )
