import unittest
from unittest.mock import AsyncMock, patch
from gpt_image_26_queue import process_image26, enqueue_image26_job, Image26EnqueueUnknown
from gpt_image_26_kie import GPTImage26PreflightError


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

    async def test_confirmed_failure_retries_settlement_not_provider(self):
        from gpt_image_26_kie import GPTImage26TaskFailed
        redis = FakeRedis()
        async def fail(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("failed-task")
            raise GPTImage26TaskFailed("fail")
        settle = AsyncMock(side_effect=[RuntimeError("response lost"), None])
        job = {"generation_id": "g"}
        with self.assertRaises(RuntimeError):
            await process_image26(job, fail, redis, settle_failure=settle)
        processor = AsyncMock()
        self.assertTrue(await process_image26(dict(job), processor, redis, settle_failure=settle))
        processor.assert_not_awaited()
        self.assertEqual(settle.await_count, 2)
        self.assertTrue(await process_image26(dict(job), processor, redis, settle_failure=settle))
        self.assertEqual(settle.await_count, 2)

    async def test_preflight_failure_refunds_without_provider_submission(self):
        redis = FakeRedis()
        async def preflight(job, **kw):
            raise GPTImage26PreflightError("missing KIE token")
        settle = AsyncMock()
        job = {"generation_id": "preflight"}
        self.assertTrue(await process_image26(job, preflight, redis, settle_failure=settle))
        settle.assert_awaited_once_with(job)
        self.assertEqual(await redis.get("astrabot:image26:submission:preflight"), "terminal")

    async def test_pending_never_refunds(self):
        from gpt_image_26_kie import GPTImage26KIEPendingError
        redis = FakeRedis()
        async def pending(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("pending-task")
            raise GPTImage26KIEPendingError("timeout")
        settle = AsyncMock()
        with self.assertRaises(GPTImage26KIEPendingError):
            await process_image26({"generation_id": "g"}, pending, redis, settle_failure=settle)
        settle.assert_not_awaited()
