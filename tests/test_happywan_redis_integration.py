"""Real Redis contract tests for HappyWan, using only a fake KIE HTTP client.

The workflow supplies an ephemeral Redis service container. No external provider,
billing database, or paid generation is contacted.
"""
import asyncio
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import queue_redis
from happywan_config import HAPPYWAN_QUEUE_NAME
from happywan_transport import HappyWanFailed, HappyWanPending, RedisHappyWanJournal, submit_happywan


class _Response:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {"code": 200, "data": {"taskId": "kie-task-test-1"}}


class _FakeKieClient:
    def __init__(self):
        self.posts = []

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        await asyncio.sleep(0.02)
        return _Response()


class HappyWanRedisIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not os.getenv("REDIS_URL"):
            self.skipTest("REDIS_URL is supplied by the isolated GitHub Actions Redis service")
        await queue_redis._reset_redis_client()
        self.redis = await queue_redis.get_redis()
        await self.redis.ping()
        suffix = uuid4().hex
        self.queue_name = "happywan-ci-" + suffix
        self.job_id = "queue-job-" + suffix
        self.provider_job_id = "provider-job-" + suffix

    async def asyncTearDown(self):
        if not hasattr(self, "redis"):
            return
        try:
            await self.redis.delete(
                queue_redis._reliable_stream_key(self.queue_name),
                queue_redis._reliable_dedupe_key(self.queue_name, self.job_id),
                queue_redis._reliable_state_key(self.queue_name, self.job_id),
                RedisHappyWanJournal(self.redis)._key(self.provider_job_id),
                RedisHappyWanJournal(self.redis)._key(self.job_id),
            )
        finally:
            await queue_redis._reset_redis_client()

    async def test_reliable_queue_dedupe_requeue_state_and_ack(self):
        job = {
            "job_id": self.job_id,
            "kind": "workspace_video_run",
            "provider": "happywan",
            "prompt": "offline contract test only",
        }
        stream = queue_redis._reliable_stream_key(self.queue_name)

        self.assertEqual(
            await queue_redis.enqueue_reliable_job(job, self.queue_name, dedupe_ttl_sec=0),
            self.job_id,
        )
        self.assertTrue(
            await queue_redis.reliable_job_was_enqueued(
                queue_name=self.queue_name, job_id=self.job_id
            )
        )
        self.assertEqual(await self.redis.xlen(stream), 1)

        # A duplicate submission is acknowledged by the existing durable
        # dedupe receipt and must not append a second stream entry.
        await queue_redis.enqueue_reliable_job(job, self.queue_name, dedupe_ttl_sec=0)
        self.assertEqual(await self.redis.xlen(stream), 1)

        first = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="happywan-ci-worker-a",
            timeout_sec=1,
            stale_after_sec=300,
        )
        self.assertIsNotNone(first)
        self.assertEqual(first["job_id"], self.job_id)
        self.assertTrue(await queue_redis.touch_reliable_job(queue_name=self.queue_name, job=first))

        state = await queue_redis.set_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
            updates={"phase": "provider_running", "task_id": "kie-task-test-1"},
        )
        self.assertEqual(state["task_id"], "kie-task-test-1")
        self.assertEqual(
            (await queue_redis.get_reliable_job_state(
                queue_name=self.queue_name, job_id=self.job_id
            ))["phase"],
            "provider_running",
        )

        # Simulate a worker restart: requeue atomically ACKs/removes the old
        # delivery and creates one replacement without losing the job payload.
        self.assertTrue(
            await queue_redis.requeue_reliable_job(queue_name=self.queue_name, job=first)
        )
        self.assertEqual(await self.redis.xlen(stream), 1)

        second = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="happywan-ci-worker-b",
            timeout_sec=1,
            stale_after_sec=300,
        )
        self.assertIsNotNone(second)
        self.assertEqual(second["job_id"], self.job_id)
        self.assertTrue(
            await queue_redis.ack_reliable_job(queue_name=self.queue_name, job=second)
        )
        self.assertFalse(
            await queue_redis.ack_reliable_job(queue_name=self.queue_name, job=second)
        )
        self.assertEqual(await self.redis.xlen(stream), 0)

        # The permanent receipt survives ACK, so an old callback cannot
        # resurrect a completed request.
        await queue_redis.enqueue_reliable_job(job, self.queue_name, dedupe_ttl_sec=0)
        self.assertEqual(await self.redis.xlen(stream), 0)
        self.assertTrue(
            await queue_redis.reliable_job_was_enqueued(
                queue_name=self.queue_name, job_id=self.job_id
            )
        )

    async def test_named_happywan_queue_uses_dedicated_real_redis_client(self):
        dedicated_url = os.getenv("REDIS_URL")
        job_id = "dedicated-client-" + uuid4().hex
        queue_name = HAPPYWAN_QUEUE_NAME
        stream = queue_redis._reliable_stream_key(queue_name)
        dedupe_key = queue_redis._reliable_dedupe_key(queue_name, job_id)
        state_key = queue_redis._reliable_state_key(queue_name, job_id)

        try:
            with patch.dict(
                os.environ,
                {
                    "HAPPYWAN_REDIS_URL": dedicated_url,
                    "HAPPYWAN_STAGING_MODE": "true",
                    "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                    "SUPABASE_URL": "https://stage.example.net",
                    "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                    "SUPABASE_SERVICE_KEY": "test-stage-key",
                    "KIE_API_TOKEN": "test-kie-token",
                },
            ):
                dedicated_client = await queue_redis.get_redis(queue_name)
                self.assertIsNot(dedicated_client, self.redis)
                await dedicated_client.ping()

                job = {"job_id": job_id, "kind": "workspace_video_run", "provider": "happywan"}
                await queue_redis.enqueue_reliable_job(job, queue_name, dedupe_ttl_sec=0)
                self.assertEqual(await dedicated_client.xlen(stream), 1)

                received = await queue_redis.dequeue_reliable_job(
                    queue_name=queue_name,
                    consumer_name="happywan-dedicated-client-test",
                    timeout_sec=1,
                    stale_after_sec=300,
                )
                self.assertIsNotNone(received)
                self.assertEqual(received["job_id"], job_id)
                await queue_redis.set_reliable_job_state(
                    queue_name=queue_name, job_id=job_id, updates={"phase": "smoke_test"}
                )
                self.assertEqual(
                    (await queue_redis.get_reliable_job_state(queue_name=queue_name, job_id=job_id))["phase"],
                    "smoke_test",
                )
                self.assertTrue(await queue_redis.ack_reliable_job(queue_name=queue_name, job=received))
                self.assertEqual(await dedicated_client.xlen(stream), 0)
        finally:
            await self.redis.delete(stream, dedupe_key, state_key)

    async def test_lost_worker_lease_cannot_be_refreshed_by_old_consumer(self):
        job = {
            "job_id": self.job_id,
            "kind": "workspace_video_run",
            "provider": "happywan",
            "prompt": "offline lease ownership test only",
        }
        stream, group = (
            queue_redis._reliable_stream_key(self.queue_name),
            queue_redis._reliable_group_name(self.queue_name),
        )
        await queue_redis.enqueue_reliable_job(job, self.queue_name, dedupe_ttl_sec=0)
        first = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="happywan-ci-worker-old",
            timeout_sec=1,
            stale_after_sec=300,
        )
        self.assertIsNotNone(first)

        claimed = await self.redis.xclaim(
            stream,
            group,
            "happywan-ci-worker-new",
            min_idle_time=0,
            message_ids=[first["_reliable_stream_id"]],
        )
        self.assertEqual(len(claimed), 1)
        self.assertFalse(
            await queue_redis.touch_reliable_job(queue_name=self.queue_name, job=first)
        )

        recovered = dict(first)
        recovered["_reliable_consumer"] = "happywan-ci-worker-new"
        self.assertTrue(
            await queue_redis.touch_reliable_job(queue_name=self.queue_name, job=recovered)
        )
        self.assertTrue(
            await queue_redis.ack_reliable_job(queue_name=self.queue_name, job=recovered)
        )


    async def test_real_worker_consumer_persists_task_id_and_acks_job(self):
        import happywan_worker

        workspace_worker_jobs = types.ModuleType("app.services.workspace_worker_jobs")
        workspace_worker_jobs.process_tg_happywan_video_job = AsyncMock(return_value=False)

        processed = asyncio.Event()
        seen = {}
        client = _FakeKieClient()
        payload = {
            "model": "happywan/video",
            "input": {"prompt": "offline worker consumer test only", "resolution": "720P"},
        }

        async def fake_process_workspace_job(job, *, on_provider_task_id):
            seen.update(job)
            task_id = await submit_happywan(
                client=client,
                journal=RedisHappyWanJournal(self.redis),
                job_id=job["job_id"],
                payload=payload,
                token="fake-test-token",
                initial_submission=bool(job.get("initial_submission")),
            )
            await on_provider_task_id(task_id)
            processed.set()
            return True

        workspace_worker_jobs.process_workspace_video_job = fake_process_workspace_job

        charge_ref_id = str(uuid4())
        job = {
            "job_id": self.job_id,
            "charge_ref_id": charge_ref_id,
            "kind": "workspace_video_run",
            "provider": "happywan",
            "prompt": "offline worker consumer test only",
        }
        stream = queue_redis._reliable_stream_key(self.queue_name)

        with (
            patch.dict(sys.modules, {"app.services.workspace_worker_jobs": workspace_worker_jobs}),
            patch("happywan_worker.HAPPYWAN_QUEUE_NAME", self.queue_name),
            patch("happywan_worker.load_happywan_task_id", return_value=""),
            patch("happywan_worker.is_happywan_provider_submission_started", return_value=False),
            patch("happywan_worker.persist_happywan_task_id", return_value=True),
            patch("happywan_worker.wan3_release_enqueue_marker", new=AsyncMock(return_value=True)),
        ):
            await queue_redis.enqueue_reliable_job(
                job, self.queue_name, dedupe_ttl_sec=0
            )
            worker_task = asyncio.create_task(happywan_worker._happywan_worker_slot(1))
            try:
                await asyncio.wait_for(processed.wait(), timeout=5)
                state = {}
                stream_length = 1
                for _ in range(100):
                    state = await queue_redis.get_reliable_job_state(
                        queue_name=self.queue_name, job_id=self.job_id
                    )
                    stream_length = await self.redis.xlen(stream)
                    if state.get("terminal") == "completed" and stream_length == 0:
                        break
                    await asyncio.sleep(0.02)

                self.assertTrue(seen.get("initial_submission"))
                self.assertEqual(len(client.posts), 1)
                self.assertEqual(client.posts[0][0], "https://api.kie.ai/api/v1/jobs/createTask")
                self.assertEqual(state.get("task_id"), "kie-task-test-1")
                self.assertEqual(state.get("terminal"), "completed")
                self.assertEqual(state.get("phase"), "completed")
                self.assertEqual(stream_length, 0)
            finally:
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass

    async def test_real_redis_provider_journal_allows_only_one_fake_kie_post(self):
        journal = RedisHappyWanJournal(self.redis)
        client = _FakeKieClient()
        payload = {
            "model": "happywan/video",
            "input": {"prompt": "offline contract test only", "resolution": "720P"},
        }

        results = await asyncio.gather(
            *[
                submit_happywan(
                    client=client,
                    journal=journal,
                    job_id=self.provider_job_id,
                    payload=payload,
                    token="fake-test-token",
                    initial_submission=True,
                )
                for _ in range(8)
            ],
            return_exceptions=True,
        )

        self.assertEqual(len(client.posts), 1)
        self.assertEqual(client.posts[0][0], "https://api.kie.ai/api/v1/jobs/createTask")
        self.assertIn("kie-task-test-1", results)
        self.assertTrue(
            all(
                result == "kie-task-test-1" or isinstance(result, HappyWanPending)
                for result in results
            )
        )

        # A recovery call reuses the saved task ID; it never creates another POST.
        recovered = await submit_happywan(
            client=client,
            journal=journal,
            job_id=self.provider_job_id,
            payload=payload,
            token="fake-test-token",
            initial_submission=False,
        )
        self.assertEqual(recovered, "kie-task-test-1")
        self.assertEqual(len(client.posts), 1)

    async def test_redis_keeps_definitive_rejection_available_to_a_new_worker(self):
        journal = RedisHappyWanJournal(self.redis)
        posts = []

        def fake_kie(request):
            posts.append(request.method)
            return httpx.Response(200, json={"code": 402})

        async with httpx.AsyncClient(transport=httpx.MockTransport(fake_kie)) as client:
            args = dict(client=client, job_id=self.provider_job_id, token="test",
                        payload={"model": "happywan/video", "input": {"prompt": "test"}})
            with self.assertRaisesRegex(HappyWanFailed, "402"):
                await submit_happywan(**args, journal=journal, initial_submission=True)
            recovered = RedisHappyWanJournal(self.redis)
            self.assertEqual(await recovered.get_rejection_code(self.provider_job_id), "402")
            self.assertEqual(await recovered.get_task_id(self.provider_job_id), "")
            with self.assertRaisesRegex(HappyWanFailed, "402"):
                await submit_happywan(**args, journal=recovered)
        self.assertEqual(posts, ["POST"])


if __name__ == "__main__":
    unittest.main()
