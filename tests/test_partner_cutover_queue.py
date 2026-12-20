import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.partner_cutover import enqueue_recovered_purchase


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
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
