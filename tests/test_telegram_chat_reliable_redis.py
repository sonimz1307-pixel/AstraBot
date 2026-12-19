"""Real Redis integration tests for the Telegram AI chat Streams queue."""
import ast
import asyncio
import os
import pathlib
import unittest
from uuid import uuid4

TEST_REDIS_URL = os.getenv("NABEX_TEST_REDIS_URL", "").strip()
if TEST_REDIS_URL:
    # Never inherit a developer/production REDIS_URL in this integration test.
    os.environ["REDIS_URL"] = TEST_REDIS_URL
else:
    os.environ.pop("REDIS_URL", None)

import queue_redis


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


@unittest.skipUnless(TEST_REDIS_URL, "isolated NABEX_TEST_REDIS_URL is required")
class TelegramChatReliableRedisIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        suffix = uuid4().hex
        self.queue_name = f"tg_chat_it_{suffix}"
        self.job_id = f"tg_chat_job_{suffix}"
        self.redis = await queue_redis.get_redis(self.queue_name)
        self.stream = queue_redis._reliable_stream_key(self.queue_name)
        self.group = queue_redis._reliable_group_name(self.queue_name)
        self.legacy_list = queue_redis._queue_key(self.queue_name)

    async def asyncTearDown(self):
        keys = [
            self.stream,
            f"{self.stream}:dead_letter",
            self.legacy_list,
            queue_redis._reliable_dedupe_key(self.queue_name, self.job_id),
            queue_redis._reliable_state_key(self.queue_name, self.job_id),
            queue_redis._reliable_submission_key(self.queue_name, self.job_id),
        ]
        try:
            await self.redis.delete(*keys)
        finally:
            # Each isolated async test owns a fresh loop; close the shared pool before it ends.
            await queue_redis._reset_redis_client(self.queue_name)

    async def test_reconciler_requires_a_live_matching_entry_before_confirming(self):
        from wan3_reliable import wan3_reliable_enqueue_known, wan3_release_enqueue_marker

        args = dict(queue_name=self.queue_name, job_id=self.job_id)
        key = queue_redis._reliable_dedupe_key(self.queue_name, self.job_id)
        self.assertIs(await wan3_reliable_enqueue_known(**args), False)
        await queue_redis.enqueue_reliable_job({"job_id": self.job_id}, self.queue_name)
        self.assertIs(await wan3_reliable_enqueue_known(**args, make_durable=False), True)
        self.assertGreater(await self.redis.ttl(key), 0)
        self.assertIs(await wan3_reliable_enqueue_known(**args), True)
        self.assertEqual(await self.redis.ttl(key), -1)
        await wan3_release_enqueue_marker(**args)
        self.assertGreater(await self.redis.ttl(key), 0)
        await self.redis.xdel(self.stream, await self.redis.get(key))
        self.assertIsNone(await wan3_reliable_enqueue_known(**args))
        self.assertEqual(await self.redis.ttl(key), -1)
        other = await self.redis.xadd(self.stream, {"job_id": "unrelated"})
        for value in (other, "1", "broken"):
            await self.redis.set(key, value, ex=60)
            self.assertIsNone(await wan3_reliable_enqueue_known(**args))
            self.assertEqual(await self.redis.ttl(key), -1)
        self.assertEqual(await self.redis.xlen(self.stream), 1)

    async def test_enqueue_deduplicates_and_ack_clears_pending_entry(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70001,
            "user_id": 70001,
            "text": "synthetic test only",
        }
        first = await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)
        second = await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        self.assertEqual(first, self.job_id)
        self.assertEqual(second, self.job_id)
        self.assertEqual(await self.redis.xlen(self.stream), 1)

        received = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-dedupe-test",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNotNone(received)
        self.assertEqual(received["job_id"], self.job_id)
        self.assertTrue(await queue_redis.touch_reliable_job(
            queue_name=self.queue_name, job=received,
        ))
        self.assertTrue(await queue_redis.ack_reliable_job(
            queue_name=self.queue_name, job=received,
        ))
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)

    async def test_stale_dedupe_receipt_does_not_report_missing_stream_job_as_enqueued(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70004,
            "user_id": 70004,
            "text": "synthetic stale receipt test",
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)
        receipt_key = queue_redis._reliable_dedupe_key(self.queue_name, self.job_id)
        receipt = await self.redis.get(receipt_key)
        self.assertRegex(str(receipt), r"^[0-9]+-[0-9]+$")
        await self.redis.xdel(self.stream, receipt)

        with self.assertRaisesRegex(RuntimeError, "Stream entry cannot be verified"):
            await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        self.assertIsNone(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_receipt_for_another_job_is_inconclusive_and_blocks_retry(self):
        receipt = await self.redis.xadd(self.stream, {"job_id": "other", "payload": "{}"})
        key = queue_redis._reliable_dedupe_key(self.queue_name, self.job_id)
        await self.redis.set(key, receipt)
        self.assertIsNone(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))
        with self.assertRaisesRegex(RuntimeError, "Stream entry cannot be verified"):
            await queue_redis.enqueue_reliable_job({"job_id": self.job_id}, self.queue_name)
        self.assertEqual(await self.redis.xlen(self.stream), 1)
        self.assertEqual(await self.redis.get(key), receipt)

    async def test_legacy_dedupe_receipt_fails_closed(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70005,
            "user_id": 70005,
            "text": "synthetic legacy receipt test",
        }
        receipt_key = queue_redis._reliable_dedupe_key(self.queue_name, self.job_id)
        await self.redis.set(receipt_key, "1", ex=3600)

        with self.assertRaisesRegex(RuntimeError, "Stream entry cannot be verified"):
            await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        self.assertIsNone(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_invalid_stream_payload_is_preserved_in_dead_letter_stream(self):
        await queue_redis._ensure_reliable_group(self.queue_name)
        await self.redis.xadd(self.stream, {"payload": "{not-json"})
        received = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-poison-test",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNone(received)
        dead_letter = await self.redis.xrange(f"{self.stream}:dead_letter")
        self.assertEqual(len(dead_letter), 1)
        fields = dead_letter[0][1]
        self.assertEqual(fields["reason"], "invalid_json")
        self.assertEqual(fields["raw_payload"], "{not-json")
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_missing_stream_payload_is_preserved_in_dead_letter_stream(self):
        await queue_redis._ensure_reliable_group(self.queue_name)
        await self.redis.xadd(self.stream, {"unexpected_field": "synthetic"})
        received = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-missing-payload-test",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNone(received)
        dead_letter = await self.redis.xrange(f"{self.stream}:dead_letter")
        self.assertEqual(len(dead_letter), 1)
        fields = dead_letter[0][1]
        self.assertEqual(fields["reason"], "missing_payload")
        self.assertEqual(fields["raw_payload"], "")
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_dead_letter_quarantine_is_idempotent_before_source_ack(self):
        await queue_redis._ensure_reliable_group(self.queue_name)
        message_id = await self.redis.xadd(self.stream, {"payload": "{bad"})
        rows = await self.redis.xreadgroup(
            self.group, "poison-retry-test", streams={self.stream: ">"}, count=1,
        )
        self.assertEqual(str(rows[0][1][0][0]), str(message_id))
        first = await queue_redis._quarantine_reliable_message(
            queue_name=self.queue_name, message_id=str(message_id),
            payload="{bad", reason="invalid_json",
        )
        second = await queue_redis._quarantine_reliable_message(
            queue_name=self.queue_name, message_id=str(message_id),
            payload="{bad", reason="invalid_json",
        )
        self.assertTrue(first)
        self.assertFalse(second)
        dead_letter = await self.redis.xrange(f"{self.stream}:dead_letter")
        self.assertEqual(len(dead_letter), 1)
        self.assertEqual(dead_letter[0][1]["source_message_id"], str(message_id))
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)
        self.assertEqual(await self.redis.xlen(self.stream), 0)

    async def test_legacy_list_job_is_promoted_without_losing_payload(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70002,
            "user_id": 70002,
            "text": "legacy synthetic test",
        }
        await queue_redis.enqueue_job(job, queue_name=self.queue_name)
        self.assertEqual(await self.redis.llen(self.legacy_list), 1)

        received = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-legacy-test",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNotNone(received)
        self.assertEqual(received["job_id"], self.job_id)
        self.assertEqual(received["text"], "legacy synthetic test")
        self.assertEqual(await self.redis.llen(self.legacy_list), 0)
        self.assertTrue(await queue_redis.ack_reliable_job(
            queue_name=self.queue_name, job=received,
        ))

    async def test_restarted_worker_reclaims_stale_job_and_acks_after_handler(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70003,
            "user_id": 70003,
            "text": "restart recovery synthetic test",
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

        abandoned = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-before-restart",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNotNone(abandoned)
        await self.redis.execute_command(
            "XCLAIM",
            self.stream,
            self.group,
            "telegram-chat-crashed-worker",
            0,
            abandoned["_reliable_stream_id"],
            "IDLE",
            120000,
            "JUSTID",
        )

        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "_tg_chat_reliable_worker_slot")
        module = ast.Module(body=[node], type_ignores=[])
        dequeue_calls = 0

        async def dequeue_once(**kwargs):
            nonlocal dequeue_calls
            dequeue_calls += 1
            if dequeue_calls > 1:
                raise asyncio.CancelledError
            return await queue_redis.dequeue_reliable_job(**kwargs)

        async def heartbeat(_queue_name, _job, stop):
            await stop.wait()

        handled = []

        async def handler(recovered_job):
            handled.append(recovered_job)
            return True

        namespace = {
            "Any": __import__("typing").Any,
            "Dict": __import__("typing").Dict,
            "Optional": __import__("typing").Optional,
            "asyncio": asyncio,
            "os": os,
            "uuid": __import__("uuid"),
            "dequeue_reliable_job": dequeue_once,
            "touch_reliable_job": queue_redis.touch_reliable_job,
            "ack_reliable_job": queue_redis.ack_reliable_job,
            "_tg_chat_reliable_lease_heartbeat": heartbeat,
            "_handle": handler,
            "_job_kind": lambda item: str(item.get("kind") or "").strip().lower(),
            "TG_CHAT_RELIABLE_STALE_SEC": 60,
            "print": lambda *args, **kwargs: None,
        }
        exec(compile(module, "worker_chat.py", "exec"), namespace)

        with self.assertRaises(asyncio.CancelledError):
            await namespace["_tg_chat_reliable_worker_slot"](self.queue_name, 0)

        self.assertEqual(len(handled), 1)
        self.assertEqual(handled[0]["job_id"], self.job_id)
        self.assertEqual(handled[0]["_reliable_consumer"].split(":")[:3], [
            "chat_worker", "tg_chat", str(os.getpid()),
        ])
        self.assertEqual((await self.redis.xpending(self.stream, self.group))["pending"], 0)


    async def test_fenced_enqueue_detects_missing_stream_entry_without_requeue(self):
        job = {
            "job_id": self.job_id,
            "kind": "paid_video_generation",
            "chat_id": 70004,
            "user_id": 70004,
            "prompt": "synthetic payload",
        }
        nonce = "synthetic-submission-nonce"
        owner = "synthetic-owner"
        submission_key = queue_redis._reliable_submission_key(self.queue_name, self.job_id)
        dedupe_key = queue_redis._reliable_dedupe_key(self.queue_name, self.job_id)
        await self.redis.hset(submission_key, mapping={
            "nonce": nonce, "owner_token": owner, "status": "charged",
        })

        first = await queue_redis.enqueue_reliable_submission_job(
            job, self.queue_name, submission_nonce=nonce, owner_token=owner,
        )
        self.assertEqual(first, {"status": "enqueued", "enqueued": True, "inserted": True})
        stream_id = await self.redis.get(dedupe_key)
        self.assertRegex(stream_id, r"^\d+-\d+$")
        self.assertEqual(await self.redis.xlen(self.stream), 1)

        duplicate = await queue_redis.enqueue_reliable_submission_job(
            job, self.queue_name, submission_nonce=nonce, owner_token="retry-owner",
        )
        self.assertEqual(duplicate, {"status": "enqueued", "enqueued": True, "inserted": False})
        self.assertEqual(await self.redis.xlen(self.stream), 1)

        other = await self.redis.xadd(self.stream, {"job_id": "unrelated", "payload": "{}"})
        await self.redis.set(dedupe_key, other)
        mismatch = await queue_redis.enqueue_reliable_submission_job(
            job, self.queue_name, submission_nonce=nonce, owner_token="retry-owner",
        )
        self.assertEqual(mismatch, {"status": "receipt_unverifiable", "enqueued": False, "inserted": False})
        self.assertEqual(await self.redis.xlen(self.stream), 2)
        await self.redis.set(dedupe_key, stream_id)
        await self.redis.xdel(self.stream, other)
        await self.redis.xdel(self.stream, stream_id)
        missing = await queue_redis.enqueue_reliable_submission_job(
            job, self.queue_name, submission_nonce=nonce, owner_token="retry-owner",
        )
        self.assertEqual(missing, {"status": "entry_missing", "enqueued": False, "inserted": False})
        self.assertEqual(await self.redis.xlen(self.stream), 0)
        self.assertEqual(await self.redis.hget(submission_key, "status"), "enqueued")


    async def test_enqueue_receipt_requires_live_stream_entry_for_confirmation(self):
        job = {
            "job_id": self.job_id,
            "kind": "tg_ai_chat",
            "chat_id": 70005,
            "user_id": 70005,
            "text": "synthetic receipt test",
        }
        await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)
        self.assertIs(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ), True)

        received = await queue_redis.dequeue_reliable_job(
            queue_name=self.queue_name,
            consumer_name="telegram-chat-receipt-test",
            timeout_sec=1,
            stale_after_sec=60,
        )
        self.assertIsNotNone(received)
        self.assertTrue(await queue_redis.ack_reliable_job(
            queue_name=self.queue_name, job=received,
        ))
        self.assertIsNone(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))


if __name__ == "__main__":
    unittest.main()
