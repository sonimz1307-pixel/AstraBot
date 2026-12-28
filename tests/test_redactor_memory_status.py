import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import worker_redactor as worker
from worker_memory_status import memory_status, read_status


class RedactorMemoryStatus(IsolatedAsyncioTestCase):
    async def test_counts_handlers_waiting_for_slots_and_finishing(self):
        async with memory_status("redactor") as path, asyncio.timeout(10):
            for loop, handler, queue in [
                (worker._site_loop, "_handle_site", "site"),
                (worker._kling_loop, "_handle_kling3_kie", "kling3"),
                (worker._tg_stt_loop, "_handle_tg_stt", "tg_stt"),
            ]:
                with self.subTest(queue=queue):
                    jobs = asyncio.Queue()
                    for number in range(2):
                        jobs.put_nowait({"number": number})
                    slot = asyncio.Semaphore(1)
                    waiting = asyncio.Queue()
                    releases = [asyncio.Event(), asyncio.Event()]
                    done = asyncio.Queue()

                    async def pop(**kwargs):
                        return await jobs.get()

                    async def handle(job, sem):
                        number = job["number"]
                        waiting.put_nowait(number)
                        async with slot:
                            await releases[number].wait()
                        done.put_nowait(number)

                    with patch.object(worker, "dequeue_job", pop), patch.object(worker, handler, handle):
                        consumer = asyncio.create_task(loop())
                        try:
                            await waiting.get()
                            await waiting.get()
                            self.assertEqual((await read_status(path))["by_queue"], {queue: 2})
                            releases[0].set()
                            await done.get()
                            self.assertEqual((await read_status(path))["by_queue"], {queue: 1})
                            releases[1].set()
                            await done.get()
                            self.assertEqual((await read_status(path))["legacy_inflight"], 0)
                        finally:
                            for release in releases:
                                release.set()
                            consumer.cancel()
                            await asyncio.gather(consumer, return_exceptions=True)
