import ast
import math
import pathlib
import unittest
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock
from uuid import uuid4

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "main.py"


def _extract_function(name, namespace):
    source = MAIN.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(MAIN))
    node = next(
        item for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name
    )
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(module, str(MAIN), "exec"), namespace)
    return namespace[name]


class YooKassaPartnerDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def make_enqueue(self, enqueue_job):
        namespace = {
            "Any": Any,
            "Dict": Dict,
            "math": math,
            "Optional": Optional,
            "uuid4": uuid4,
            "PARTNER_EVENTS_QUEUE_NAME": "test_partner_events",
            "_resolve_partner_referred_user_id": lambda uid: uid,
            "enqueue_job": enqueue_job,
        }
        return _extract_function("_enqueue_partner_topup_event", namespace)

    async def test_required_delivery_propagates_queue_failure(self):
        enqueue = AsyncMock(side_effect=RuntimeError("redis unavailable"))
        send = self.make_enqueue(enqueue)
        with self.assertRaisesRegex(RuntimeError, "redis unavailable"):
            await send(
                user_id=101, payment_id="yk-test-1", amount_rub=100,
                tokens=50, provider="yookassa", raise_on_error=True,
            )
        enqueue.assert_awaited_once()

    async def test_invalid_partner_event_identity_fails_closed_when_required(self):
        enqueue = AsyncMock()
        send = self.make_enqueue(enqueue)
        with self.assertRaisesRegex(ValueError, "invalid partner top-up event identity"):
            await send(
                user_id=101, payment_id="", amount_rub=100,
                tokens=50, provider="yookassa", raise_on_error=True,
            )
        enqueue.assert_not_awaited()

    async def test_unresolved_partner_identity_fails_closed_when_required(self):
        enqueue = AsyncMock()
        namespace = {
            "Any": Any,
            "Dict": Dict,
            "math": math,
            "Optional": Optional,
            "uuid4": uuid4,
            "PARTNER_EVENTS_QUEUE_NAME": "test_partner_events",
            "_resolve_partner_referred_user_id": lambda uid: 0,
            "enqueue_job": enqueue,
        }
        send = _extract_function("_enqueue_partner_topup_event", namespace)
        with self.assertRaisesRegex(ValueError, "invalid partner top-up event identity"):
            await send(
                user_id=101, payment_id="yk-unresolved-identity", amount_rub=100,
                tokens=50, provider="yookassa", raise_on_error=True,
            )
        enqueue.assert_not_awaited()

    async def test_legacy_best_effort_mode_still_suppresses_queue_failure(self):
        enqueue = AsyncMock(side_effect=RuntimeError("redis unavailable"))
        send = self.make_enqueue(enqueue)
        await send(
            user_id=101, payment_id="yk-test-2", amount_rub=100,
            tokens=50, provider="yookassa",
        )
        enqueue.assert_awaited_once()

    async def test_applied_payment_replay_retries_partner_enqueue(self):
        enqueue = AsyncMock(return_value=True)
        namespace = {
            "Any": Any,
            "Dict": Dict,
            "Optional": Optional,
            "asyncio": __import__("asyncio"),
            "get_balance": AsyncMock(return_value=100),
            "get_subscription_plan": AsyncMock(return_value={}),
            "tg_send_message": AsyncMock(),
            "_help_menu_for": lambda uid: {},
            "_enqueue_partner_topup_event": enqueue,
        }
        post_apply = _extract_function("_yookassa_post_apply_side_effects", namespace)
        # Payment is already applied; a webhook replay must still retry the
        # partner event, while it must not repeat buyer notification/credit.
        await post_apply({
            "user_id": 101, "payment_id": "yk-replay-1", "tokens": 50,
            "amount_rub": 100, "payment_type": "topup", "newly_applied": False,
        }, event="payment.succeeded")
        enqueue.assert_awaited_once()
        namespace["tg_send_message"].assert_not_awaited()

    async def test_partner_enqueue_error_escapes_post_apply_for_webhook_retry(self):
        enqueue = AsyncMock(side_effect=RuntimeError("redis unavailable"))
        namespace = {
            "Any": Any,
            "Dict": Dict,
            "Optional": Optional,
            "asyncio": __import__("asyncio"),
            "get_balance": AsyncMock(return_value=100),
            "get_subscription_plan": AsyncMock(return_value={}),
            "tg_send_message": AsyncMock(),
            "_help_menu_for": lambda uid: {},
            "_enqueue_partner_topup_event": enqueue,
        }
        post_apply = _extract_function("_yookassa_post_apply_side_effects", namespace)
        with self.assertRaisesRegex(RuntimeError, "redis unavailable"):
            await post_apply({
                "user_id": 101, "payment_id": "yk-replay-2", "tokens": 50,
                "amount_rub": 100, "payment_type": "topup", "newly_applied": False,
            }, event="payment.succeeded")
        enqueue.assert_awaited_once()

    def test_required_partner_delivery_propagates_workspace_identity_lookup_failure(self):
        class BrokenQuery:
            def select(self, *_args):
                return self
            def eq(self, *_args):
                return self
            def limit(self, *_args):
                return self
            def execute(self):
                raise RuntimeError("workspace lookup unavailable")

        class BrokenSupabase:
            def table(self, _name):
                return BrokenQuery()

        resolver = _extract_function(
            "_resolve_partner_referred_user_id",
            {"sb": BrokenSupabase(), "print": lambda *_args, **_kwargs: None},
        )
        with self.assertRaisesRegex(RuntimeError, "workspace lookup unavailable"):
            resolver(101, raise_on_error=True)

    def test_required_partner_delivery_fails_when_workspace_database_client_missing(self):
        resolver = _extract_function(
            "_resolve_partner_referred_user_id",
            {"sb": None, "print": lambda *_args, **_kwargs: None},
        )
        with self.assertRaisesRegex(RuntimeError, "workspace identity lookup is unavailable"):
            resolver(101, raise_on_error=True)

    def test_non_required_partner_identity_lookup_keeps_legacy_fallback(self):
        class BrokenQuery:
            def select(self, *_args):
                return self
            def eq(self, *_args):
                return self
            def limit(self, *_args):
                return self
            def execute(self):
                raise RuntimeError("workspace lookup unavailable")

        class BrokenSupabase:
            def table(self, _name):
                return BrokenQuery()

        resolver = _extract_function(
            "_resolve_partner_referred_user_id",
            {"sb": BrokenSupabase(), "print": lambda *_args, **_kwargs: None},
        )
        self.assertEqual(resolver(101), 101)

    def test_yookassa_post_apply_requires_partner_queue_ack(self):
        tree = ast.parse(MAIN.read_text(encoding="utf-8"))
        side_effects = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_yookassa_post_apply_side_effects"
        )
        calls = [
            node for node in ast.walk(side_effects)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_enqueue_partner_topup_event"
        ]
        self.assertEqual(len(calls), 1)
        keywords = {kw.arg: kw.value for kw in calls[0].keywords}
        self.assertIsInstance(keywords.get("raise_on_error"), ast.Constant)
        self.assertIs(keywords["raise_on_error"].value, True)


if __name__ == "__main__":
    unittest.main()
