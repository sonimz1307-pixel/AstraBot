import os
import unittest
from unittest.mock import AsyncMock, patch

import yookassa_flow


class Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class YooKassaRefundFetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "YOOKASSA_SHOP_ID": "10001",
            "YOOKASSA_SECRET_KEY": "live-secret",
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def payment(self, **changes):
        value = {
            "id": "payment-1",
            "test": False,
            "paid": True,
            "status": "succeeded",
            "amount": {"value": "100.00", "currency": "RUB"},
            "recipient": {"account_id": "10001"},
            "metadata": {
                "yookassa_account": "legacy",
                "yookassa_shop_id": "10001",
                "product_id": "nabex",
            },
        }
        value.update(changes)
        return value

    async def test_refund_fetch_verifies_originating_live_payment(self):
        client = AsyncMock()
        client.get.side_effect = [
            Response({
                "id": "refund-1",
                "payment_id": "payment-1",
                "status": "succeeded",
                "amount": {"value": "25.00", "currency": "RUB"},
            }),
            Response(self.payment()),
        ]
        manager = AsyncMock()
        manager.__aenter__.return_value = client
        manager.__aexit__.return_value = False
        with patch.object(yookassa_flow.httpx, "AsyncClient", return_value=manager):
            result = await yookassa_flow.fetch_yookassa_refund("refund-1")
        self.assertEqual(result["id"], "refund-1")
        self.assertEqual(result["_originating_payment_amount"], "100.00")
        self.assertEqual(client.get.await_count, 2)
        self.assertTrue(client.get.await_args_list[0].args[0].endswith("/refunds/refund-1"))
        self.assertTrue(client.get.await_args_list[1].args[0].endswith("/payments/payment-1"))

    async def test_refund_fetch_rejects_uncaptured_originating_payment(self):
        client = AsyncMock()
        client.get.side_effect = [
            Response({"id": "refund-1", "payment_id": "payment-1"}),
            Response(self.payment(paid=False, status="pending")),
        ]
        manager = AsyncMock()
        manager.__aenter__.return_value = client
        manager.__aexit__.return_value = False
        with patch.object(yookassa_flow.httpx, "AsyncClient", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "not captured"):
                await yookassa_flow.fetch_yookassa_refund("refund-1")
        self.assertEqual(client.get.await_count, 2)

    async def test_refund_fetch_rejects_test_originating_payment(self):
        client = AsyncMock()
        client.get.side_effect = [
            Response({"id": "refund-1", "payment_id": "payment-1"}),
            Response(self.payment(test=True)),
        ]
        manager = AsyncMock()
        manager.__aenter__.return_value = client
        manager.__aexit__.return_value = False
        with patch.object(yookassa_flow.httpx, "AsyncClient", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "live payment proof"):
                await yookassa_flow.fetch_yookassa_refund("refund-1")
        self.assertEqual(client.get.await_count, 2)

    async def test_refund_fetch_rejects_mismatched_refund_id(self):
        client = AsyncMock()
        client.get.return_value = Response({"id": "other-refund", "payment_id": "payment-1"})
        manager = AsyncMock()
        manager.__aenter__.return_value = client
        manager.__aexit__.return_value = False
        with patch.object(yookassa_flow.httpx, "AsyncClient", return_value=manager):
            with self.assertRaisesRegex(RuntimeError, "refund id mismatch"):
                await yookassa_flow.fetch_yookassa_refund("refund-1")
        self.assertEqual(client.get.await_count, 1)


if __name__ == "__main__":
    unittest.main()
