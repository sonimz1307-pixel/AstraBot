import unittest
from unittest.mock import AsyncMock, patch
from gpt_image_26_queue import process_image26, enqueue_image26_job, Image26EnqueueUnknown


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, nx=False):
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def eval(self, script, n, key, value):
        if self.data.get(key) in {"submitting", value}:
            self.data[key] = value
            return 1
        return 0


class Image26QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_crash_before_task_id_blocks_resubmit(self):
        redis = FakeRedis()
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            raise RuntimeError("lost response")
        with self.assertRaises(RuntimeError):
            await process_image26({"generation_id": "g"}, crash, redis)
        processor = AsyncMock()
        self.assertFalse(await process_image26({"generation_id": "g"}, processor, redis))
        processor.assert_not_awaited()

    async def test_restart_after_task_id_resumes_and_terminal_skips(self):
        redis = FakeRedis()
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("saved")
            raise RuntimeError("restart")
        with self.assertRaises(RuntimeError):
            await process_image26({"generation_id": "g"}, crash, redis)
        async def resume(job, **kw):
            self.assertEqual(job["resume_task_id"], "saved")
            await kw["on_provider_task_id"]("saved")
        self.assertTrue(await process_image26({"generation_id": "g"}, resume, redis))
        processor = AsyncMock()
        self.assertTrue(await process_image26({"generation_id": "g"}, processor, redis))
        processor.assert_not_awaited()

    async def test_enqueue_lost_response_known(self):
        with patch("gpt_image_26_queue.enqueue_reliable_job", side_effect=RuntimeError()), patch("gpt_image_26_queue.reliable_job_was_enqueued", return_value=True):
            self.assertEqual(await enqueue_image26_job({"job_id": "g"}), "g")

    async def test_enqueue_unknown_not_refundable(self):
        with patch("gpt_image_26_queue.enqueue_reliable_job", side_effect=RuntimeError()), patch("gpt_image_26_queue.reliable_job_was_enqueued", return_value=None):
            with self.assertRaises(Image26EnqueueUnknown):
                await enqueue_image26_job({"job_id": "g"})
