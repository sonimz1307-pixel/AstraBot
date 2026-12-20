import ast
import asyncio
import os
import pathlib
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock

os.environ.setdefault(
    "REDIS_URL",
    os.getenv("NABEX_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
)

import queue_redis


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


class PartnerEventsRedisIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        suffix = uuid4().hex
        self.queue_name = f"partner_events_it_{suffix}"
        self.dead_letter_queue = f"{self.queue_name}_dead"
        self.job_id = f"partner_job_{suffix}"
        self.payment_id = f"synthetic_payment_{suffix}"
        self.redis = await queue_redis.get_redis()
        self.stream = queue_redis._reliable_stream_key(self.queue_name)
        self.legacy_queue_key = queue_redis._queue_key(self.queue_name)
        self.group = queue_redis._reliable_group_name(self.queue_name)
        self.dead_stream = queue_redis._reliable_stream_key(self.dead_letter_queue)
        self.dead_group = queue_redis._reliable_group_name(self.dead_letter_queue)

    async def asyncTearDown(self):
        keys = [
            self.stream,
            self.dead_stream,
            self.legacy_queue_key,
            queue_redis._reliable_state_key(self.queue_name, self.job_id),
            queue_redis._reliable_dedupe_key(self.queue_name, self.job_id),
            queue_redis._reliable_dedupe_key(
                self.dead_letter_queue, f"partner_dead_letter_{self.job_id}"
            ),
        ]
        try:
            await self.redis.delete(*keys)
        finally:
            # IsolatedAsyncioTestCase uses a fresh loop per test; do not keep
            # the module-level Redis pool bound to a closed event loop.
            await queue_redis._reset_redis_client()

    async def _mark_pending_as_abandoned(self, job):
        # Redis 7 XCLAIM IDLE lets the test model a process that disappeared
        # without ACK. The real recovery path still performs XPENDING + XCLAIM.
        result = await self.redis.execute_command(
            "XCLAIM",
            self.stream,
            self.group,
            "worker-that-crashed",
            0,
            job["_reliable_stream_id"],
            "IDLE",
            30000,
            "JUSTID",
        )
        self.assertTrue(result)

    def _worker_slot(self, handler):
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "_partner_events_worker_slot")
        module = ast.Module(body=[node], type_ignores=[])

        calls = 0

        async def dequeue_once(**kwargs):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise asyncio.CancelledError
            return await queue_redis.dequeue_reliable_job(**kwargs)

        async def heartbeat(_job):
            await asyncio.Event().wait()

        env = {
            "asyncio": asyncio,
            "os": os,
            "uuid": __import__("uuid"),
            "datetime": __import__("datetime").datetime,
            "timezone": __import__("datetime").timezone,
            "PARTNER_EVENTS_QUEUE_NAME": self.queue_name,
            "PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME": self.dead_letter_queue,
            "PARTNER_EVENTS_RELIABLE_STALE_SEC": 0,
            "PARTNER_EVENTS_MAX_ATTEMPTS": 5,
            "PARTNER_EVENTS_RETRY_BASE_SEC": 0,
            "PARTNER_EVENTS_RETRY_MAX_SEC": 0,
            "dequeue_reliable_job": dequeue_once,
            "get_reliable_job_state": queue_redis.get_reliable_job_state,
            "set_reliable_job_state": queue_redis.set_reliable_job_state,
            "ack_reliable_job": queue_redis.ack_reliable_job,
            "touch_reliable_job": queue_redis.touch_reliable_job,
            "requeue_reliable_job": queue_redis.requeue_reliable_job,
            "enqueue_reliable_job": queue_redis.enqueue_reliable_job,
            "_partner_events_lease_heartbeat": heartbeat,
            "_handle": handler,
        }
        exec(compile(module, "worker_chat.py", "exec"), env)
        return env["_partner_events_worker_slot"]

    async def test_restart_recovers_pending_topup_and_preserves_payment_identity(self):
        job = {
            "job_id": self.job_id,
            "kind": "partner_topup",
            "source_payment_id": self.payment_id,
            "payment_amount_rub": 1250,
            "referred_user_id": 70001,
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        abandoned = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="worker-before-restart",
            timeout_sec=1,
            stale_after_sec=0,
        )
        self.assertIsNotNone(abandoned)
        self.assertEqual(abandoned["source_payment_id"], self.payment_id)
        await self._mark_pending_as_abandoned(abandoned)

        handled_payment_ids = []

        async def handle(recovered_job):
            handled_payment_ids.append(recovered_job["source_payment_id"])

        worker_slot = self._worker_slot(handle)
        with self.assertRaises(asyncio.CancelledError):
            await worker_slot(0)

        self.assertEqual(handled_payment_ids, [self.payment_id])
        state = await queue_redis.get_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
        )
        self.assertEqual(state.get("terminal"), "completed")
        pending = await self.redis.xpending(self.stream, self.group)
        self.assertEqual(pending["pending"], 0)

    async def test_completed_pending_replay_is_acked_without_running_handler_again(self):
        job = {
            "job_id": self.job_id,
            "kind": "partner_topup",
            "source_payment_id": self.payment_id,
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        abandoned = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="worker-before-crash-after-commit",
            timeout_sec=1,
            stale_after_sec=0,
        )
        self.assertIsNotNone(abandoned)

        # Simulate the crash window after the idempotent business operation and
        # durable completion marker, but before XACK reached Redis.
        await queue_redis.set_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
            updates={"terminal": "completed", "phase": "completed"},
            ttl_sec=3600,
        )
        await self._mark_pending_as_abandoned(abandoned)

        handler = AsyncMock()
        worker_slot = self._worker_slot(handler)
        with self.assertRaises(asyncio.CancelledError):
            await worker_slot(0)

        handler.assert_not_awaited()
        pending = await self.redis.xpending(self.stream, self.group)
        self.assertEqual(pending["pending"], 0)
        state = await queue_redis.get_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
        )
        self.assertEqual(state.get("terminal"), "completed")

    async def test_dead_letter_enqueue_is_deduplicated_in_real_redis_stream(self):
        job = {
            "job_id": self.job_id,
            "kind": "partner_topup",
            "source_payment_id": self.payment_id,
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)
        active = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="worker-max-attempts",
            timeout_sec=1,
            stale_after_sec=0,
        )
        self.assertIsNotNone(active)

        dead_letter = {
            "job_id": f"partner_dead_letter_{self.job_id}",
            "kind": "partner_event_dead_letter",
            "original_job": {
                "job_id": self.job_id,
                "source_payment_id": self.payment_id,
            },
            "attempts": 5,
            "last_error_type": "TimeoutError",
        }
        await queue_redis.enqueue_reliable_job(
            dead_letter,
            queue_name=self.dead_letter_queue,
            dedupe_ttl_sec=0,
        )
        await queue_redis.enqueue_reliable_job(
            dead_letter,
            queue_name=self.dead_letter_queue,
            dedupe_ttl_sec=0,
        )

        self.assertEqual(await self.redis.xlen(self.dead_stream), 1)
        await queue_redis.set_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
            updates={"terminal": "dead_lettered", "phase": "dead_lettered"},
            ttl_sec=3600,
        )
        self.assertTrue(
            await queue_redis.ack_reliable_job(
                queue_name=self.queue_name,
                job=active,
            )
        )

        stored_dead_letter = await queue_redis.dequeue_reliable_job(
            queue_name=self.dead_letter_queue,
            consumer_name="dead-letter-auditor",
            timeout_sec=1,
            stale_after_sec=0,
        )
        self.assertIsNotNone(stored_dead_letter)
        self.assertEqual(
            stored_dead_letter["original_job"]["source_payment_id"],
            self.payment_id,
        )
        self.assertTrue(
            await queue_redis.ack_reliable_job(
                queue_name=self.dead_letter_queue,
                job=stored_dead_letter,
            )
        )


    async def test_legacy_list_topup_is_promoted_and_processed_by_reliable_worker(self):
        job = {
            "job_id": self.job_id,
            "kind": "partner_topup",
            "source_payment_id": self.payment_id,
            "payment_amount_rub": 1250,
            "referred_user_id": 70001,
        }
        await queue_redis.enqueue_job(job, queue_name=self.queue_name)
        self.assertEqual(await self.redis.llen(self.legacy_queue_key), 1)

        handled = []

        async def handle(promoted_job):
            handled.append(promoted_job)

        worker_slot = self._worker_slot(handle)
        with self.assertRaises(asyncio.CancelledError):
            await worker_slot(0)

        self.assertEqual(len(handled), 1)
        self.assertEqual(handled[0]["source_payment_id"], self.payment_id)
        state = await queue_redis.get_reliable_job_state(
            queue_name=self.queue_name,
            job_id=self.job_id,
        )
        self.assertEqual(state.get("terminal"), "completed")
        self.assertEqual(await self.redis.llen(self.legacy_queue_key), 0)
        pending = await self.redis.xpending(self.stream, self.group)
        self.assertEqual(pending["pending"], 0)


    async def test_token_delivery_through_reliable_queue(self):
        from test_partner_token_delivery import DeliveryTests
        from unittest.mock import patch

        fixture = DeliveryTests()
        fixture.setUp()
        fixture.refresh.return_value["payment_id"] = self.payment_id
        job = {
            "job_id": self.job_id,
            "kind": "partner_topup",
            "source_payment_id": self.payment_id,
            "payment_provider": "yookassa",
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        async def handle(event):
            result = await fixture.module.deliver_token_reward(
                event["payment_provider"], event["source_payment_id"]
            )
            if result.get("ok") is not True:
                raise RuntimeError("Partner token delivery not confirmed")

        with patch.dict(os.environ, {
            "PARTNER_REWARDS_MODE": "tokens",
            "PARTNER_TOKEN_DELIVERY_ENABLED": "1",
        }):
            with self.assertRaises(asyncio.CancelledError):
                await self._worker_slot(handle)(0)

        self.assertEqual(fixture.refresh.await_count, 2)
        self.assertEqual(
            [c.args[0] for c in fixture.db.rpc.call_args_list],
            ["nabex_prepare_partner_token_purchase",
             "nabex_credit_verified_partner_purchase"],
        )
        state = await queue_redis.get_reliable_job_state(
            queue_name=self.queue_name, job_id=self.job_id
        )
        self.assertEqual(state.get("terminal"), "completed")
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)


if __name__ == "__main__":
    unittest.main()
