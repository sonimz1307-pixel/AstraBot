"""Offline contract tests for the YooKassa-to-partner enqueue boundary.

The production helper is extracted from main.py so this test never imports or
connects to billing services, Supabase, Redis, or a payment provider.
"""
import ast
import asyncio
from pathlib import Path
from typing import Any, Dict, Optional
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]


def _load_helper():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        item for item in tree.body
        if isinstance(item, ast.AsyncFunctionDef)
        and item.name == "_enqueue_partner_topup_event"
    )
    module = ast.Module(body=[node], type_ignores=[])
    env = {
        "Any": Any,
        "Dict": Dict,
        "Optional": Optional,
        "uuid4": uuid4,
        "PARTNER_EVENTS_QUEUE_NAME": "test_partner_events",
        "_resolve_partner_referred_user_id": lambda uid: 0,
        "enqueue_job": AsyncMock(),
        "print": lambda *args, **kwargs: None,
    }
    exec(compile(module, "main.py", "exec"), env)
    return env


class YooKassaPartnerEnqueueTests(IsolatedAsyncioTestCase):
    async def test_unreferred_payment_is_a_normal_skip_even_in_strict_mode(self):
        env = _load_helper()
        result = await env["_enqueue_partner_topup_event"](
            user_id=70001,
            payment_id="synthetic-unreferred-payment",
            amount_rub=1250,
            tokens=125,
            provider="yookassa",
            raise_on_error=True,
        )
        self.assertFalse(result)
        env["enqueue_job"].assert_not_awaited()

    async def test_referred_payment_is_enqueued(self):
        env = _load_helper()
        env["_resolve_partner_referred_user_id"] = lambda uid: 70002
        result = await env["_enqueue_partner_topup_event"](
            user_id=70001,
            payment_id="synthetic-referred-payment",
            amount_rub=1250,
            tokens=125,
            provider="yookassa",
            raise_on_error=True,
        )
        self.assertTrue(result)
        env["enqueue_job"].assert_awaited_once()
        job = env["enqueue_job"].await_args.args[0]
        self.assertEqual(job["kind"], "partner_topup")
        self.assertEqual(job["referred_user_id"], 70002)
        self.assertEqual(job["source_payment_id"], "synthetic-referred-payment")

    async def test_invalid_referred_payment_payload_still_raises_in_strict_mode(self):
        env = _load_helper()
        env["_resolve_partner_referred_user_id"] = lambda uid: 70002
        with self.assertRaisesRegex(ValueError, "invalid partner top-up event"):
            await env["_enqueue_partner_topup_event"](
                user_id=70001,
                payment_id="",
                amount_rub=1250,
                tokens=125,
                provider="yookassa",
                raise_on_error=True,
            )
        env["enqueue_job"].assert_not_awaited()

    async def test_referred_enqueue_failure_propagates_in_strict_mode(self):
        env = _load_helper()
        env["_resolve_partner_referred_user_id"] = lambda uid: 70002
        env["enqueue_job"].side_effect = RuntimeError("synthetic Redis unavailable")
        with self.assertRaisesRegex(RuntimeError, "synthetic Redis unavailable"):
            await env["_enqueue_partner_topup_event"](
                user_id=70001,
                payment_id="synthetic-enqueue-failure",
                amount_rub=1250,
                tokens=125,
                provider="yookassa",
                raise_on_error=True,
            )


if __name__ == "__main__":
    unittest.main()
