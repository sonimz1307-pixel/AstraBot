import ast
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

    async def test_legacy_best_effort_mode_still_suppresses_queue_failure(self):
        enqueue = AsyncMock(side_effect=RuntimeError("redis unavailable"))
        send = self.make_enqueue(enqueue)
        await send(
            user_id=101, payment_id="yk-test-2", amount_rub=100,
            tokens=50, provider="yookassa",
        )
        enqueue.assert_awaited_once()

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
