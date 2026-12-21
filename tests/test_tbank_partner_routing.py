import os
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from test_tbank_payments import bank


class TBankPartnerRoutingTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.order = {"id": str(uuid4())}
        self.job_id = "partner:recovery:tbank:tb-" + self.order["id"]
        self.enqueue = AsyncMock(return_value=self.job_id)
        self.legacy = Mock(return_value={"ok": True})

        self.enterContext(patch.dict(sys.modules, {
            "queue_redis": types.SimpleNamespace(
                enqueue_reliable_job=self.enqueue)
        }))
        self.enterContext(patch.object(
            bank, "deliver_partner", self.legacy))
        self.enterContext(patch.dict(os.environ, {
            "PARTNER_REWARDS_MODE": "tokens",
            "PARTNER_EVENTS_QUEUE_NAME": "partner_events"
        }))

    async def test_token_route(self):
        result = await bank.route_partner_delivery(self.order)
        self.assertTrue(result["queued"])
        self.legacy.assert_not_called()
        self.enqueue.assert_awaited_once_with({
            "kind": "partner_topup",
            "job_id": self.job_id,
            "payment_provider": "tbank",
            "source_payment_id": "tb-" + self.order["id"],
            "requires_token_routing": True,
        }, queue_name="partner_events")

    async def test_rub_route(self):
        os.environ["PARTNER_REWARDS_MODE"] = "rub"
        await bank.route_partner_delivery(self.order)
        self.legacy.assert_called_once_with(self.order)
        self.enqueue.assert_not_awaited()

    async def test_subscription(self):
        self.order["plan_code"] = "test"
        result = await bank.route_partner_delivery(self.order)
        self.assertEqual(result["skipped"], "subscription")
        self.enqueue.assert_not_awaited()
        self.legacy.assert_not_called()

    async def test_queue_failure(self):
        self.enqueue.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await bank.route_partner_delivery(self.order)
        self.legacy.assert_not_called()

    async def test_missing_receipt(self):
        self.enqueue.return_value = None
        with self.assertRaises(RuntimeError):
            await bank.route_partner_delivery(self.order)

    async def test_stable_identity(self):
        await bank.route_partner_delivery(self.order)
        await bank.route_partner_delivery(self.order)
        self.assertEqual(
            self.enqueue.call_args_list[0],
            self.enqueue.call_args_list[1])

    async def test_unknown_mode(self):
        os.environ["PARTNER_REWARDS_MODE"] = "review"
        with self.assertRaises(RuntimeError):
            await bank.route_partner_delivery(self.order)
        self.enqueue.assert_not_awaited()
        self.legacy.assert_not_called()
