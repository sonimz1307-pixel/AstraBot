import unittest
from unittest.mock import AsyncMock, patch
from nano_banana_3_queue import process_nb3, enqueue_nb3_job, NanoBanana3EnqueueUnknown
from nano_banana_3_kie import NanoBanana3PreflightError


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


class NanoBanana3QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_crash_before_task_id_blocks_resubmit(self):
        redis = FakeRedis()
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            raise RuntimeError("lost response")
        with self.assertRaises(RuntimeError):
            await process_nb3({"generation_id": "g"}, crash, redis)
        processor = AsyncMock()
        self.assertFalse(await process_nb3({"generation_id": "g"}, processor, redis))
        processor.assert_not_awaited()

    async def test_restart_after_task_id_resumes_and_terminal_skips(self):
        redis = FakeRedis()
        async def crash(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("saved")
            raise RuntimeError("restart")
        with self.assertRaises(RuntimeError):
            await process_nb3({"generation_id": "g"}, crash, redis)
        async def resume(job, **kw):
            self.assertEqual(job["resume_task_id"], "saved")
            await kw["on_provider_task_id"]("saved")
        self.assertTrue(await process_nb3({"generation_id": "g"}, resume, redis))
        processor = AsyncMock()
        self.assertTrue(await process_nb3({"generation_id": "g"}, processor, redis))
        processor.assert_not_awaited()

    async def test_enqueue_lost_response_known(self):
        with patch("nano_banana_3_queue.enqueue_reliable_job", side_effect=RuntimeError()), patch("nano_banana_3_queue.reliable_job_was_enqueued", return_value=True):
            self.assertEqual(await enqueue_nb3_job({"job_id": "g", "generation_id": "g", "kind": "workspace_image_run", "provider": "nano_banana_3"}), "g")

    async def test_enqueue_unknown_not_refundable(self):
        with patch("nano_banana_3_queue.enqueue_reliable_job", side_effect=RuntimeError()), patch("nano_banana_3_queue.reliable_job_was_enqueued", return_value=None):
            with self.assertRaises(NanoBanana3EnqueueUnknown):
                await enqueue_nb3_job({"job_id": "g", "generation_id": "g", "kind": "workspace_image_run", "provider": "nano_banana_3"})

    async def test_confirmed_failure_retries_settlement_not_provider(self):
        from nano_banana_3_kie import NanoBanana3TaskFailed
        redis = FakeRedis()
        async def fail(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("failed-task")
            raise NanoBanana3TaskFailed("fail")
        settle = AsyncMock(side_effect=[RuntimeError("response lost"), None])
        job = {"generation_id": "g"}
        with self.assertRaises(RuntimeError):
            await process_nb3(job, fail, redis, settle_failure=settle)
        processor = AsyncMock()
        self.assertTrue(await process_nb3(dict(job), processor, redis, settle_failure=settle))
        processor.assert_not_awaited()
        self.assertEqual(settle.await_count, 2)
        self.assertTrue(await process_nb3(dict(job), processor, redis, settle_failure=settle))
        self.assertEqual(settle.await_count, 2)

    async def test_preflight_failure_refunds_without_provider_submission(self):
        redis = FakeRedis()
        async def preflight(job, **kw):
            raise NanoBanana3PreflightError("missing KIE token")
        settle = AsyncMock()
        job = {"generation_id": "preflight"}
        self.assertTrue(await process_nb3(job, preflight, redis, settle_failure=settle))
        settle.assert_awaited_once_with(job)
        self.assertEqual(await redis.get("astrabot:nb3:submission:preflight"), "terminal")

    async def test_preflight_cannot_overwrite_concurrent_submission(self):
        redis = FakeRedis()
        key = "astrabot:nb3:submission:g"
        original_set = redis.set

        async def competing_set(name, value, nx=False):
            if value == "failed:preflight":
                redis.data[key] = "task:active"
            return await original_set(name, value, nx=nx)

        redis.set = competing_set
        settle = AsyncMock()
        processor = AsyncMock(side_effect=NanoBanana3PreflightError("preflight"))
        with self.assertRaises(NanoBanana3PreflightError):
            await process_nb3({"generation_id": "g"}, processor, redis, settle_failure=settle)
        settle.assert_not_awaited()
        self.assertEqual(await redis.get(key), "task:active")

    async def test_pending_never_refunds(self):
        from nano_banana_3_kie import NanoBanana3PendingError
        redis = FakeRedis()
        async def pending(job, **kw):
            await kw["before_provider_submit"]()
            await kw["on_provider_task_id"]("pending-task")
            raise NanoBanana3PendingError("timeout")
        settle = AsyncMock()
        with self.assertRaises(NanoBanana3PendingError):
            await process_nb3({"generation_id": "g"}, pending, redis, settle_failure=settle)
        settle.assert_not_awaited()

    async def test_invalid_enqueue_never_reaches_redis(self):
        with patch("nano_banana_3_queue.enqueue_reliable_job", new=AsyncMock()) as enqueue:
            for job in ({"job_id": "g"}, {"job_id": "other", "generation_id": "g", "kind": "workspace_image_run", "provider": "nano_banana_3"}):
                with self.assertRaises(ValueError):
                    await enqueue_nb3_job(job)
            enqueue.assert_not_awaited()


class NanoBanana3WorkerGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_is_disabled_by_default_and_never_dequeues(self):
        from nano_banana_3_queue import nb3_worker
        with patch("nano_banana_3_queue.dequeue_reliable_job", new_callable=AsyncMock) as dequeue:
            await nb3_worker(AsyncMock())
        dequeue.assert_not_awaited()

    async def test_worker_requires_explicit_enablement(self):
        from nano_banana_3_queue import nb3_worker
        with patch("nano_banana_3_queue.dequeue_reliable_job", new_callable=AsyncMock) as dequeue:
            with patch("nano_banana_3_queue.get_redis", new_callable=AsyncMock) as get_redis:
                await nb3_worker(AsyncMock(), enabled=False)
        dequeue.assert_not_awaited()
        get_redis.assert_not_awaited()
