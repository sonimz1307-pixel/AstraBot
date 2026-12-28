import unittest

from queue_intake_buffer import pause_ingress, resume_ingress
from queue_redis import (
    _reset_redis_client, _queue_key, _reliable_stream_key, ack_reliable_job,
    dequeue_job, dequeue_reliable_job, enqueue_job, enqueue_job_delayed,
    enqueue_reliable_job, get_redis, promote_due_delayed_jobs,
)
from tg_update_queue import _keys, ack_tg_update_job, dequeue_tg_update_job, enqueue_tg_update_job


class IntakeBufferStaging(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await _reset_redis_client()

    async def test_legacy_media(self):
        q = "intake_staging_media"
        r = await get_redis()
        await enqueue_job({"job_id": "active"}, q)
        active = await dequeue_job(timeout_sec=1, queue_name=q)
        ticket = await pause_ingress(r, _queue_key(q), "list")
        await enqueue_job({"job_id": "held"}, q)
        await enqueue_job_delayed({"job_id": "delayed"}, queue_name=q, not_before_ts=1)
        await promote_due_delayed_jobs(q)
        self.assertIsNone(await dequeue_job(timeout_sec=1, queue_name=q))
        self.assertEqual(active["job_id"], "active")
        self.assertEqual(await r.llen(_queue_key(q) + ":intake-held"), 2)
        await resume_ingress(r, _queue_key(q), ticket)
        ids = [(await dequeue_job(timeout_sec=1, queue_name=q))["job_id"] for _ in range(2)]
        self.assertEqual(ids, ["held", "delayed"])
        self.assertIsNone(await dequeue_job(timeout_sec=1, queue_name=q))

    async def test_telegram_ack_and_duplicate(self):
        q = "intake_staging_tg"
        r = await get_redis()
        await enqueue_tg_update_job({"job_id": "active", "update": {}}, q)
        active = await dequeue_tg_update_job(timeout_sec=1, queue_name=q)
        ticket = await pause_ingress(r, _keys(q)["ready"], "telegram")
        for _ in range(2):
            await enqueue_tg_update_job({"job_id": "held", "update": {}}, q)
        self.assertIsNone(await dequeue_tg_update_job(timeout_sec=0.1, queue_name=q))
        self.assertTrue(await ack_tg_update_job("active", queue_name=q, lease_owner=active["_lease_owner"]))
        self.assertEqual(await r.zcard(_keys(q)["processing"]), 0)
        await resume_ingress(r, _keys(q)["ready"], ticket)
        held = await dequeue_tg_update_job(timeout_sec=1, queue_name=q)
        self.assertEqual(held["job_id"], "held")
        self.assertTrue(await ack_tg_update_job("held", queue_name=q, lease_owner=held["_lease_owner"]))
        await enqueue_tg_update_job({"job_id": "held", "update": {}}, q)
        self.assertIsNone(await dequeue_tg_update_job(timeout_sec=0.1, queue_name=q))

    async def test_reliable_stream_batches_and_ack(self):
        q = "intake_staging_stream"
        r = await get_redis(q)
        stream = _reliable_stream_key(q)
        await enqueue_reliable_job({"job_id": "active"}, q)
        active = await dequeue_reliable_job(queue_name=q, consumer_name="old", timeout_sec=1)
        ticket = await pause_ingress(r, stream, "stream")
        for i in range(101):
            await enqueue_reliable_job({"job_id": f"held-{i}"}, q)
        await enqueue_reliable_job({"job_id": "held-0"}, q)
        self.assertIsNone(await dequeue_reliable_job(queue_name=q, consumer_name="old", timeout_sec=1))
        self.assertTrue(await ack_reliable_job(queue_name=q, job=active))
        await resume_ingress(r, stream, ticket)
        for i in range(101):
            item = await dequeue_reliable_job(queue_name=q, consumer_name="new", timeout_sec=1)
            self.assertEqual(item["job_id"], f"held-{i}")
            self.assertTrue(await ack_reliable_job(queue_name=q, job=item))
        self.assertIsNone(await dequeue_reliable_job(queue_name=q, consumer_name="new", timeout_sec=1))
