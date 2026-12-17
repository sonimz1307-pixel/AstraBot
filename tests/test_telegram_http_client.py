"""Offline HTTP lifetime and request regression tests."""
import asyncio
import unittest
from unittest.mock import patch

import httpx
import telegram_http_client as pool


class TelegramHttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.created = []
        self.requests = []
        real_client = httpx.AsyncClient

        async def handler(request):
            self.requests.append(request)
            return httpx.Response(200, json={"ok": True})

        def factory(**kwargs):
            client = real_client(transport=httpx.MockTransport(handler), **kwargs)
            self.created.append(client)
            return client

        patcher = patch.object(pool.httpx, "AsyncClient", side_effect=factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_reuses_clients_by_original_timeout_and_closes_on_exit(self):
        async with pool.telegram_http_pool():
            async with pool.telegram_http_client(timeout=15) as first:
                await first.post("https://telegram.invalid/answerCallbackQuery", json={"id": "test"})
            self.assertFalse(first.is_closed)
            async with pool.telegram_http_client(timeout=15) as second:
                self.assertIs(first, second)
                await second.post("https://telegram.invalid/sendChatAction", json={"action": "typing"})
            async with pool.telegram_http_client(timeout=30) as message:
                self.assertIsNot(first, message)
                self.assertEqual(message.timeout.read, 30)
            self.assertEqual(first.timeout.read, 15)
            self.assertEqual(len(self.created), 2)
        self.assertTrue(all(c.is_closed for c in self.created))
        self.assertEqual(len(self.requests), 2)

    async def test_no_scope_keeps_previous_per_call_lifetime(self):
        async with pool.telegram_http_client(timeout=15) as first:
            self.assertFalse(first.is_closed)
        self.assertTrue(first.is_closed)
        async with pool.telegram_http_client(timeout=15) as second:
            self.assertIsNot(first, second)
        self.assertTrue(second.is_closed)

    async def test_scope_closes_clients_on_exception(self):
        with self.assertRaises(RuntimeError):
            async with pool.telegram_http_pool():
                async with pool.telegram_http_client(timeout=15):
                    raise RuntimeError("synthetic")
        self.assertTrue(self.created[0].is_closed)

    async def test_concurrent_requests_share_scope_without_extra_clients(self):
        async def request():
            async with pool.telegram_http_client(timeout=15) as client:
                await client.post("https://telegram.invalid/action")
                return client

        async with pool.telegram_http_pool():
            clients = await asyncio.gather(*(request() for _ in range(10)))
            self.assertTrue(all(c is clients[0] for c in clients))
            self.assertEqual(len(self.created), 1)
        self.assertEqual(len(self.requests), 10)
        self.assertTrue(clients[0].is_closed)

    async def test_inherited_scope_after_exit_uses_temporary_client(self):
        release = asyncio.Event()
        async def late_request():
            await release.wait()
            async with pool.telegram_http_client(timeout=15) as client:
                self.assertFalse(client.is_closed)
                return client

        async with pool.telegram_http_pool():
            async with pool.telegram_http_client(timeout=15) as original:
                task = asyncio.create_task(late_request())
        release.set()
        late = await task
        self.assertIsNot(original, late)
        self.assertTrue(late.is_closed)
        self.assertTrue(original.is_closed)


if __name__ == "__main__":
    unittest.main()
