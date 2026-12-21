"""Offline regression tests for the actual legacy SiteMedia consumer.

Extract only the function to avoid importing billing/provider clients.
"""
import ast
import asyncio
import os
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import patch


def load_consumer(dequeue, handle, promote):
    path = Path(__file__).resolve().parents[1] / "worker_workspace_media.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "_consume_queue")
    scope = dict(asyncio=asyncio, os=os, Any=Any, Dict=Dict, Optional=Optional,
                 dequeue_job=dequeue, _handle=handle,
                 promote_due_delayed_jobs=promote, DELAYED_PROMOTE_BATCH_SIZE=50)
    for name in ("VIDEO", "OMNI", "MUSIC", "TTS", "TG_TTS", "VEO_RELAX", "GROK15"):
        scope[name + "_CONCURRENCY"] = 2
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), scope)
    return scope["_consume_queue"]


class BoundedQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_backpressure_and_resume(self):
        queue = asyncio.Queue()
        for i in range(1000):
            queue.put_nowait({"job_id": i})
        started = asyncio.Queue()
        release = asyncio.Semaphore(0)

        async def dequeue(**kwargs):
            return await queue.get()

        async def handle(job):
            started.put_nowait(job["job_id"])
            await release.acquire()

        async def promote(**kwargs):
            pass

        consumer = load_consumer(dequeue, handle, promote)
        with patch.dict(os.environ, {"WORKSPACE_MEDIA_MAX_INFLIGHT_PER_QUEUE": "3"}):
            task = asyncio.create_task(consumer("fake", "test"))
            try:
                for _ in range(3):
                    await asyncio.wait_for(started.get(), 2)
                await asyncio.sleep(0)
                self.assertEqual(queue.qsize(), 997)
                release.release()
                self.assertEqual(await asyncio.wait_for(started.get(), 2), 3)
                self.assertEqual(queue.qsize(), 996)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_all_1000_jobs_complete_with_bounded_parallelism(self):
        queue = asyncio.Queue()
        for i in range(1000):
            queue.put_nowait({"job_id": i})
        active = 0
        peak = 0
        completed = set()
        finished = asyncio.Event()

        async def dequeue(**kwargs):
            return await queue.get()

        async def handle(job):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0)
                self.assertNotIn(job["job_id"], completed)
                completed.add(job["job_id"])
                if len(completed) == 1000:
                    finished.set()
            finally:
                active -= 1

        async def promote(**kwargs):
            pass

        consumer = load_consumer(dequeue, handle, promote)
        with patch.dict(os.environ, {"WORKSPACE_MEDIA_MAX_INFLIGHT_PER_QUEUE": "3"}):
            task = asyncio.create_task(consumer("fake", "stress"))
            try:
                await asyncio.wait_for(finished.wait(), 10)
                self.assertEqual(completed, set(range(1000)))
                self.assertEqual(peak, 3)
                self.assertTrue(queue.empty())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_handler_failure_releases_capacity_and_shutdown_cancels(self):
        queue = asyncio.Queue()
        for i in range(2):
            queue.put_nowait({"job_id": i})
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def dequeue(**kwargs):
            return await queue.get()

        async def handle(job):
            if job["job_id"] == 0:
                raise RuntimeError("synthetic failure")
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        async def promote(**kwargs):
            pass

        consumer = load_consumer(dequeue, handle, promote)
        with patch.dict(os.environ, {"WORKSPACE_MEDIA_MAX_INFLIGHT_PER_QUEUE": "1"}):
            task = asyncio.create_task(consumer("fake", "test"))
            try:
                await asyncio.wait_for(started.wait(), 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(stopped.is_set())


if __name__ == "__main__":
    unittest.main()
