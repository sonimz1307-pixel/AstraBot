import ast
import asyncio
import contextlib
import json
import os
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4
from urllib.parse import urlsplit

from redis.asyncio import Redis
from gen_queue_control import GenQueueControl
from siteimage_drain import SiteImageDrain, SiteImageSlot


class SiteImageDrainTests(unittest.IsolatedAsyncioTestCase):
    async def test_drain_before_restart_and_resume(self):
        url = os.environ["SITEIMAGE_TEST_REDIS"]
        self.assertIn(urlsplit(url).hostname, ("localhost", "127.0.0.1"))
        redis = Redis.from_url(url, decode_responses=True)
        self.addAsyncCleanup(redis.aclose)
        control = GenQueueControl(redis, "siteimage_test_" + uuid4().hex)
        drain = SiteImageDrain()
        slot = SiteImageSlot(1, drain)
        completed = []
        started = asyncio.Event()
        finish = asyncio.Event()

        async def handler(job):
            if job["id"] == "first":
                started.set()
                await finish.wait()
            completed.append(job["id"])

        async def pop(**kwargs):
            pair = await redis.blpop(control.queue_key, timeout=0.1)
            return json.loads(pair[1]) if pair else None

        # Run the unchanged shipping BLPOP loop without importing provider clients.
        source = Path("worker_workspace_image.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        module.body = [n for n in module.body if getattr(n, "name", "") in
                       ("_consume_queue", "_run_acquired_job")]
        ctx = dict(globals(), dequeue_job=pop)
        exec(compile(module, "worker_workspace_image.py", "exec"), ctx)
        def consumer():
            return ctx["_consume_queue"](queue_name=control.queue_key, sem=slot,
                                         processor=handler, queue_label="unit")
        async def stop(task):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        async def wait_for(predicate):
            async with asyncio.timeout(8):
                while not predicate():
                    await asyncio.sleep(0.02)
        monitor = asyncio.create_task(drain.monitor(control))
        reader = asyncio.create_task(consumer())
        self.addAsyncCleanup(stop, monitor)
        self.addAsyncCleanup(stop, reader)
        await redis.rpush(control.queue_key, '{"id":"first"}')
        await asyncio.wait_for(started.wait(), 5)
        token = await control.pause()
        await wait_for(lambda: not drain.ready.is_set())
        await redis.rpush(control.queue_key, '{"id":"second"}')
        with self.assertRaises(TimeoutError):
            await control.wait(token, 1, 0.2)
        finish.set()
        await control.wait(token, 1, 6)
        self.assertEqual(completed, ["first"])
        self.assertEqual(await redis.llen(control.queue_key), 1)
        await stop(reader)
        await stop(monitor)
        drain = SiteImageDrain()
        slot = SiteImageSlot(1, drain)
        new_reader = asyncio.create_task(consumer())
        new_monitor = asyncio.create_task(drain.monitor(control))
        self.addAsyncCleanup(stop, new_reader)
        self.addAsyncCleanup(stop, new_monitor)
        await asyncio.sleep(1.2)
        self.assertFalse(drain.ready.is_set())
        self.assertEqual(await redis.llen(control.queue_key), 1)
        self.assertTrue(await control.resume(token))
        await wait_for(lambda: len(completed) >= 2)
        self.assertEqual(completed, ["first","second"])
        self.assertEqual(await redis.llen(control.queue_key), 0)
