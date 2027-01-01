import asyncio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.services import trend_model_consumer
from redactor_pause import RedactorPause


class RedactorPauseTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.name == "posix", "Unix socket integration requires POSIX")
    async def test_local_socket_reports_and_changes_only_its_own_worker(self):
        pause, other = RedactorPause(), RedactorPause()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "control.sock"
            with patch("siteimage_pause.tempfile.TemporaryDirectory", return_value=nullcontext(directory)):
                task = asyncio.create_task(pause.serve("redactor"))
                try:
                    async with asyncio.timeout(3):
                        while not path.exists():
                            await asyncio.sleep(0.01)
                    for command, paused in (("pause", True), ("status", True), ("resume", False)):
                        reader, writer = await asyncio.open_unix_connection(path)
                        try:
                            writer.write(command.encode() + b"\n")
                            await writer.drain()
                            response = json.loads(await asyncio.wait_for(reader.readline(), 2))
                            self.assertEqual(response["paused"], paused)
                            self.assertEqual(response["drained"], paused)
                            self.assertFalse(other.command("status")["paused"])
                        finally:
                            writer.close()
                            await writer.wait_closed()
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_pause_blocks_only_this_workers_new_claims_and_waits_for_delivery(self):
        pause, other = RedactorPause(), RedactorPause()
        claim_started, release_claim, sent = (asyncio.Event() for _ in range(3))

        async def receive_before_pause():
            claim_started.set()
            await release_claim.wait()
            return {"job_id": "job-a"}

        async def deliver(job):
            await sent.wait()

        claim = asyncio.create_task(pause.receive("redis_site", receive_before_pause))
        await asyncio.wait_for(claim_started.wait(), 2)
        self.assertFalse(pause.command("pause")["drained"])
        self.assertEqual(pause.claiming["redis_site"], 1)
        new = AsyncMock(return_value={"job_id": "job-b"})
        self.assertIsNone(await pause.receive("redis_site", new, wait=False))
        new.assert_not_awaited()
        self.assertEqual(await other.receive("redis_site", new), {"job_id": "job-b"})

        release_claim.set()
        active = asyncio.create_task(pause.handle("redis_site", deliver, await asyncio.wait_for(claim, 2)))
        self.assertFalse(pause.command("status")["drained"])
        self.assertEqual(pause.active["redis_site"], 1)
        sent.set()
        await asyncio.wait_for(active, 2)
        self.assertTrue(pause.command("status")["drained"])
        pause.command("resume")
        self.assertEqual(await pause.receive("redis_site", new), {"job_id": "job-b"})

    async def test_paused_kling_retries_only_the_exact_previously_taken_entry(self):
        pause = RedactorPause()
        job = {"_reliable_stream_id": "19-0", "_reliable_consumer": "old"}
        opts = dict(queue_name="kling", consumer_name="old", stale_after_sec=30)
        with (
            patch("redactor_pause.dequeue_reliable_job", new_callable=AsyncMock, return_value=job) as dequeue,
            patch("redactor_pause.touch_reliable_job", new_callable=AsyncMock, return_value=True) as touch,
        ):
            self.assertEqual(await pause.receive_reliable("redis_kling", **opts), job)
            pause.finish_reliable("redis_kling", job, confirmed=False, retry_after=0)
            self.assertFalse(pause.command("pause")["drained"])
            self.assertEqual(await pause.receive_reliable("redis_kling", **opts), job)
            touch.assert_awaited_once_with(queue_name="kling", job=job)
            dequeue.assert_awaited_once()
            pause.finish_reliable("redis_kling", job, confirmed=True, retry_after=0)
            self.assertTrue(pause.command("status")["drained"])

    async def test_workspace_archive_remains_active_until_terminal(self):
        pause = RedactorPause()
        job = {"generation_id": "gen", "origin": "workspace"}
        await pause.receive("redis_kling", AsyncMock(return_value=job))
        await pause.handle("redis_kling", AsyncMock(), job)
        pause.command("pause")
        self.assertEqual(pause.command("status")["delivery"], {"workspace": 1})
        query = Mock()
        query.select.return_value = query
        query.in_.return_value = query
        query.execute.return_value.data = [{"id": "gen", "status": "processing"}]
        db = Mock()
        db.table.return_value = query
        worker = asyncio.create_task(pause.watch_delivery("workspace", "workspace_video_generations", lambda: db, interval=0.01))
        try:
            await asyncio.sleep(0.05)
            self.assertFalse(pause.command("status")["drained"])
            query.execute.return_value.data = [{"id": "gen", "status": "completed"}]
            async with asyncio.timeout(2):
                while not pause.command("status")["drained"]:
                    await asyncio.sleep(0.01)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def test_sql_claim_during_pause_finishes_then_waits_for_settlement(self):
        pause = RedactorPause()
        started, release_claim = threading.Event(), threading.Event()
        handled = asyncio.Event()
        q = Mock()
        q.select.return_value = q
        q.in_.return_value = q
        q.execute.return_value.data = [{"id": "run", "status": "needs_reconciliation"}]
        db = Mock()
        db.table.return_value = q

        def claim(**kwargs):
            started.set()
            release_claim.wait(3)
            return {"id": "run"}

        async def handle(*args, **kwargs):
            handled.set()

        with (
            patch.object(trend_model_consumer.finance, "touch_model_worker", return_value={"shared_workers_enabled": True}),
            patch.object(trend_model_consumer.finance, "claim_model_run", side_effect=claim) as sql,
            patch.object(trend_model_consumer.finance, "_client", return_value=db),
            patch("worker_trends._with_lease", side_effect=handle),
            patch("worker_trends.POLL_SECONDS", 0.01),
        ):
            task = asyncio.create_task(trend_model_consumer.run_model_group(
                "seedance25", ["seedance25"], asyncio.Semaphore(1), 1, pause=pause,
            ))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertFalse(pause.command("pause")["drained"])
                self.assertEqual(pause.claiming["sql"], 1)
                release_claim.set()
                await asyncio.wait_for(handled.wait(), 2)
                self.assertFalse(pause.command("status")["drained"])
                self.assertEqual(pause.command("status")["active"]["sql_delivery"], 1)
                q.execute.return_value.data = [{"id": "run", "status": "completed"}]
                async with asyncio.timeout(2):
                    while not pause.command("status")["drained"]:
                        await asyncio.sleep(0.01)
                sql.assert_called_once()
            finally:
                release_claim.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
