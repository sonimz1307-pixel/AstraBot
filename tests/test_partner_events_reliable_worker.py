import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _called_names(node):
    return {
        item.func.id for item in ast.walk(node)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
    }


class PartnerEventsReliableWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_partner_events_use_a_dedicated_reliable_consumer(self):
        main = _function(self.tree, "main")
        self.assertIn("_partner_events_worker_slot(0)", ast.get_source_segment(self.source, main))
        legacy_assignment = next(
            node for node in main.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "legacy_queues" for target in node.targets)
        )
        self.assertIsInstance(legacy_assignment.value, ast.List)
        legacy_names = {
            item.id for item in legacy_assignment.value.elts if isinstance(item, ast.Name)
        }
        self.assertNotIn("PARTNER_EVENTS_QUEUE_NAME", legacy_names)
        self.assertNotIn("TG_CHAT_OPENAI_QUEUE_NAME", legacy_names)
        self.assertNotIn("TG_CHAT_CLAUDE_QUEUE_NAME", legacy_names)
        self.assertNotIn("TG_CHAT_FABLE_QUEUE_NAME", legacy_names)
        self.assertIn("_tg_chat_reliable_worker_slot", ast.get_source_segment(self.source, main))

    def test_reliable_consumer_uses_stream_ack_recovery_and_dead_letter(self):
        slot = _function(self.tree, "_partner_events_worker_slot")
        calls = _called_names(slot)
        self.assertIn("partial(intake.reliable, dequeue_reliable_job)", ast.unparse(slot))
        for required in (
            "read_job",
            "ack_reliable_job",
            "requeue_reliable_job",
            "enqueue_reliable_job",
            "get_reliable_job_state",
            "set_reliable_job_state",
            "_handle",
        ):
            self.assertIn(required, calls)
        self.assertIn("PARTNER_EVENTS_MAX_ATTEMPTS", self.source)
        self.assertIn("PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME", self.source)
        self.assertIn('"terminal": "dead_lettered"', self.source)

    def test_worker_renews_lease_while_processing(self):
        heartbeat = _function(self.tree, "_partner_events_lease_heartbeat")
        self.assertIn("touch_reliable_job", _called_names(heartbeat))
        self.assertIn("PARTNER_EVENTS_RELIABLE_TOUCH_SEC", self.source)

    def test_terminal_state_is_checked_before_processing_and_acknowledged(self):
        slot = _function(self.tree, "_partner_events_worker_slot")
        source = ast.get_source_segment(self.source, slot)
        self.assertLess(source.index("get_reliable_job_state"), source.index("asyncio.create_task(_handle(job))"))
        completed_state = source.index('"terminal": "completed"')
        self.assertGreater(source.index("acked = await ack_reliable_job", completed_state), completed_state)

    def test_legacy_queue_tasks_have_exceptions_observed(self):
        loop = _function(self.tree, "_queue_loop")
        self.assertIn("task.add_done_callback(_observe_queue_task)", ast.get_source_segment(self.source, loop))
        observer = _function(self.tree, "_observe_queue_task")
        self.assertIn("task.result", ast.get_source_segment(self.source, observer))



class PartnerEventsBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def make_worker(self, jobs, handler, max_attempts=5):
        import asyncio
        import os
        import uuid
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "_partner_events_worker_slot")
        module = ast.Module(body=[node], type_ignores=[])
        pending = iter(jobs)
        async def dequeue(**kwargs):
            try:
                return next(pending)
            except StopIteration:
                raise asyncio.CancelledError
        async def heartbeat(job):
            await asyncio.Event().wait()
        env = dict(asyncio=asyncio, os=os, uuid=uuid, datetime=datetime, timezone=timezone,
                   PARTNER_EVENTS_QUEUE_NAME="test_partner",
                   PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME="test_dead",
                   PARTNER_EVENTS_RELIABLE_STALE_SEC=300,
                   PARTNER_EVENTS_MAX_ATTEMPTS=max_attempts,
                   PARTNER_EVENTS_RETRY_BASE_SEC=0,
                   PARTNER_EVENTS_RETRY_MAX_SEC=0,
                   dequeue_reliable_job=dequeue,
                   get_reliable_job_state=AsyncMock(return_value={}),
                   set_reliable_job_state=AsyncMock(),
                   ack_reliable_job=AsyncMock(return_value=True),
                   touch_reliable_job=AsyncMock(return_value=True),
                   requeue_reliable_job=AsyncMock(return_value=True),
                   enqueue_reliable_job=AsyncMock(),
                   _partner_events_lease_heartbeat=heartbeat,
                   _handle=handler)
        exec(compile(module, "worker_chat.py", "exec"), env)
        return env

    async def test_success_ack_follows_handler_and_state(self):
        from unittest.mock import AsyncMock
        import asyncio
        order = []
        async def handle(job):
            order.append("handle")
        env = self.make_worker([{"job_id": "test-1"}], handle)
        async def state(**kwargs):
            order.append("state")
        async def touch(**kwargs):
            order.append("touch")
            return True
        async def ack(**kwargs):
            order.append("ack")
            return True
        env["touch_reliable_job"] = AsyncMock(side_effect=touch)
        env["set_reliable_job_state"] = AsyncMock(side_effect=state)
        env["ack_reliable_job"] = AsyncMock(side_effect=ack)
        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)
        self.assertEqual(order, ["handle", "touch", "state", "ack"])

    async def test_uncertain_final_lease_leaves_job_pending_without_state_or_ack(self):
        import asyncio
        from unittest.mock import AsyncMock
        job = {"job_id": "test-lease-uncertain"}
        handler = AsyncMock()
        env = self.make_worker([job], handler)
        env["touch_reliable_job"] = AsyncMock(return_value=None)

        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)

        handler.assert_awaited_once()
        env["set_reliable_job_state"].assert_not_awaited()
        env["ack_reliable_job"].assert_not_awaited()
        env["requeue_reliable_job"].assert_not_awaited()

    async def test_business_level_partner_rejection_requeues_without_ack(self):
        import asyncio
        from typing import Any, Dict
        from unittest.mock import Mock

        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "process_partner_event")
        module = ast.Module(body=[node], type_ignores=[])
        apply_topup_event = Mock(return_value={
            "ok": False,
            "reason": "partner_rewards_mode_tokens_requires_verified_settlement",
        })
        from types import SimpleNamespace
        dispatch_env = {
            "os": SimpleNamespace(getenv=lambda key, default=None: "rub"),
            "asyncio": asyncio,
            "Dict": Dict,
            "Any": Any,
            "_job_kind": lambda job: str(job.get("kind") or ""),
            "apply_topup_event": apply_topup_event,
            "bind_referral": lambda **kwargs: {"ok": True},
            "print": lambda *args, **kwargs: None,
        }
        exec(compile(module, "worker_chat.py", "exec"), dispatch_env)
        process = dispatch_env["process_partner_event"]

        async def handle(job):
            await process(job)

        job = {
            "job_id": "partner-business-rejection",
            "kind": "partner_topup",
            "referred_user_id": 70001,
            "source_payment_id": "synthetic-token-mode-payment",
            "payment_amount_rub": 1250,
            "purchased_tokens": 125,
            "payment_provider": "tbank",
        }
        env = self.make_worker([job], handle)

        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)

        apply_topup_event.assert_called_once()
        env["ack_reliable_job"].assert_not_awaited()
        env["requeue_reliable_job"].assert_awaited_once()
        self.assertEqual(job["_partner_event_attempts"], 1)

    async def test_timeout_requeues_without_ack(self):
        import asyncio
        from unittest.mock import AsyncMock
        job = {"job_id": "test-2", "source_payment_id": "synthetic-payment"}
        env = self.make_worker([job], AsyncMock(side_effect=TimeoutError()))
        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)
        env["ack_reliable_job"].assert_not_awaited()
        env["requeue_reliable_job"].assert_awaited_once()
        self.assertEqual(job["_partner_event_attempts"], 1)
        self.assertEqual(job["source_payment_id"], "synthetic-payment")

    async def test_terminal_failure_is_preserved_before_ack(self):
        import asyncio
        from unittest.mock import AsyncMock
        job = {"job_id": "test-3", "_partner_event_attempts": 4}
        env = self.make_worker([job], AsyncMock(side_effect=TimeoutError()))
        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)
        env["enqueue_reliable_job"].assert_awaited_once()
        env["ack_reliable_job"].assert_awaited_once()
        self.assertEqual(env["set_reliable_job_state"].call_args.kwargs["updates"]["terminal"], "dead_lettered")

    async def test_completed_replay_does_not_invoke_handler(self):
        import asyncio
        from unittest.mock import AsyncMock
        handler = AsyncMock()
        env = self.make_worker([{"job_id": "test-4"}], handler)
        env["get_reliable_job_state"].return_value = {"terminal": "completed"}
        with self.assertRaises(asyncio.CancelledError):
            await env["_partner_events_worker_slot"](0)
        handler.assert_not_awaited()
        env["ack_reliable_job"].assert_awaited_once()


class PartnerEventsHeartbeatTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_redis_error_is_not_treated_as_lease_success(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "_partner_events_lease_heartbeat")
        module = ast.Module(body=[node], type_ignores=[])
        touch = AsyncMock(return_value=None)
        env = {
            "asyncio": asyncio,
            "Dict": dict,
            "Any": object,
            "PARTNER_EVENTS_RELIABLE_TOUCH_SEC": 1,
            "PARTNER_EVENTS_QUEUE_NAME": "test_partner",
            "touch_reliable_job": touch,
        }
        exec(compile(module, "worker_chat.py", "exec"), env)

        with patch("asyncio.sleep", new=AsyncMock(return_value=None)):
            with self.assertRaisesRegex(RuntimeError, "lease not confirmed"):
                await env["_partner_events_lease_heartbeat"]({"job_id": "test-heartbeat"})

        touch.assert_awaited_once()


class PartnerTopupDispatchTests(unittest.IsolatedAsyncioTestCase):
    def _process_partner_event(self, apply_topup_event):
        import asyncio
        from typing import Any, Dict
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        node = _function(ast.parse(source), "process_partner_event")
        module = ast.Module(body=[node], type_ignores=[])
        from types import SimpleNamespace
        env = {
            "os": SimpleNamespace(getenv=lambda key, default=None: "rub"),
            "asyncio": asyncio,
            "Dict": Dict,
            "Any": Any,
            "_job_kind": lambda job: str(job.get("kind") or ""),
            "apply_topup_event": apply_topup_event,
            "bind_referral": lambda **kwargs: {"ok": True},
            "print": lambda *args, **kwargs: None,
        }
        exec(compile(module, "worker_chat.py", "exec"), env)
        return env["process_partner_event"]

    async def test_partner_topup_dispatch_preserves_source_payment_identity(self):
        from unittest.mock import Mock

        apply_topup_event = Mock(return_value={"ok": True, "created": True})
        process = self._process_partner_event(apply_topup_event)
        await process({
            "kind": "partner_topup",
            "referred_user_id": 70001,
            "source_payment_id": "synthetic-payment-retry-001",
            "payment_amount_rub": 1250,
            "purchased_tokens": 125,
            "payment_provider": "yookassa",
            "meta": {"event": "payment.succeeded"},
        })

        apply_topup_event.assert_called_once_with(
            referred_user_id=70001,
            source_payment_id="synthetic-payment-retry-001",
            payment_amount_rub=1250.0,
            purchased_tokens=125,
            payment_provider="yookassa",
            meta={"event": "payment.succeeded"},
        )

    async def test_partner_topup_business_rejection_raises_for_queue_retry(self):
        from unittest.mock import Mock

        apply_topup_event = Mock(return_value={
            "ok": False,
            "reason": "partner_rewards_mode_tokens_requires_verified_settlement",
        })
        process = self._process_partner_event(apply_topup_event)
        with self.assertRaisesRegex(RuntimeError, "delivery was not confirmed"):
            await process({
                "kind": "partner_topup",
                "referred_user_id": 70001,
                "source_payment_id": "synthetic-payment-rejected-001",
                "payment_amount_rub": 1250,
                "purchased_tokens": 125,
                "payment_provider": "tbank",
            })

    async def test_partner_topup_rpc_exception_propagates_for_queue_retry(self):
        from unittest.mock import Mock

        apply_topup_event = Mock(side_effect=TimeoutError("synthetic RPC timeout"))
        process = self._process_partner_event(apply_topup_event)
        with self.assertRaisesRegex(TimeoutError, "synthetic RPC timeout"):
            await process({
                "kind": "partner_topup",
                "referred_user_id": 70001,
                "source_payment_id": "synthetic-payment-retry-002",
                "payment_amount_rub": 1250,
                "purchased_tokens": 125,
                "payment_provider": "yookassa",
            })


if __name__ == "__main__":
    unittest.main()
