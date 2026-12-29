import os
import ast
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.partner_cutover import enqueue_recovered_purchase


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_recovery_handoff_precedes_applied_marker(self):
        tree = ast.parse(Path("yookassa_recovery.py").read_text(encoding="utf-8"))
        handler = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                       and node.name == "reconcile_yookassa_payment")
        handoff = next(node for node in ast.walk(handler) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Name)
                       and node.func.id == "enqueue_recovered_purchase")
        marker = next(node for node in ast.walk(handler) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "to_thread" and node.args
                      and isinstance(node.args[0], ast.Name)
                      and node.args[0].id == "mark_yookassa_payment_applied")
        self.assertLess(handoff.lineno, marker.lineno)

    async def asyncSetUp(self):
        self.enqueue = AsyncMock()
        self.enterContext(patch.dict(sys.modules, {
            "queue_redis": SimpleNamespace(enqueue_reliable_job=self.enqueue)
        }))
        self.enterContext(patch.dict(os.environ, {"PARTNER_EVENTS_QUEUE_NAME": "test_queue"}))

    async def test_stable_identity(self):
        self.enqueue.return_value = "partner:recovery:yookassa:abc"
        await enqueue_recovered_purchase("abc")
        await enqueue_recovered_purchase("abc")
        first, second = self.enqueue.await_args_list
        self.assertEqual(first, second)
        self.assertEqual(first.kwargs["queue_name"], "test_queue")
        self.assertEqual(first.args[0]["source_payment_id"], "abc")
        self.assertTrue(first.args[0]["requires_token_routing"])

    async def test_missing_receipt(self):
        self.enqueue.return_value = None
        with self.assertRaises(RuntimeError):
            await enqueue_recovered_purchase("abc")

    async def test_queue_down(self):
        self.enqueue.side_effect = ConnectionError()
        with self.assertRaises(ConnectionError):
            await enqueue_recovered_purchase("abc")

    async def test_bad_identity(self):
        with self.assertRaises(ValueError):
            await enqueue_recovered_purchase(" abc")
        self.enqueue.assert_not_awaited()
