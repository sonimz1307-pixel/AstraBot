import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import worker_tg_with_media as host


class HostTests(unittest.IsolatedAsyncioTestCase):
    def test_child_settings_are_isolated(self):
        source = {"SUNOAPI_API_KEY": "telegram", "SITE_MEDIA_ENV_SUNOAPI_API_KEY": "media",
                  "SITE_MEDIA_UNSET": "PRICE", "PRICE": "test", "SHARED": "same"}
        telegram, media = host.child_environments(source)
        self.assertEqual(telegram, {"SUNOAPI_API_KEY": "telegram", "PRICE": "test", "SHARED": "same"})
        self.assertEqual(media, {"SUNOAPI_API_KEY": "media", "SHARED": "same"})

    def setUp(self):
        self.lease = SimpleNamespace(acquire=AsyncMock(return_value=True), release=AsyncMock())
        self.redis = SimpleNamespace(
            ping=AsyncMock(), get=AsyncMock(), set=AsyncMock(), lock=Mock(return_value=self.lease)
        )
        queues = SimpleNamespace(get_redis=AsyncMock(return_value=self.redis), _queue_key=lambda q: q)
        self.enterContext(patch.dict(sys.modules, {"queue_redis": queues}))
        self.enterContext(patch.dict(os.environ, {"RENDER_SERVICE_ID": "target"}))
        self.database = self.enterContext(patch.object(host, "check_database"))
        self.child = self.enterContext(patch.object(host, "run_child", new_callable=AsyncMock))

    async def test_standby_does_not_consume_or_acquire_a_lease(self):
        self.redis.get.return_value = None
        entered_standby = asyncio.Event()

        async def hold(_seconds):
            entered_standby.set()
            await asyncio.Future()

        with patch.object(host.asyncio, "sleep", side_effect=hold):
            task = asyncio.create_task(host.place_media())
            await asyncio.wait_for(entered_standby.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.child.assert_not_awaited()
        self.lease.acquire.assert_not_awaited()

    async def test_owned_queue_runs_media_once_after_database_check(self):
        self.redis.get.return_value = "target"
        self.child.return_value = 0
        self.assertEqual(await host.place_media(), 0)
        self.assertEqual(self.database.call_count, 2)
        self.lease.acquire.assert_awaited_once()
        self.lease.release.assert_awaited_once()
        self.child.assert_awaited_once()

    async def test_failed_network_check_does_not_consume(self):
        self.database.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await host.place_media()
        self.child.assert_not_awaited()
        self.redis.set.assert_not_awaited()

    async def test_activation_cannot_take_over_another_service(self):
        self.redis.get.return_value = "other"
        with self.assertRaisesRegex(RuntimeError, "another service"):
            await host.place_media(activate=True)
        self.redis.set.assert_awaited_once_with("site_media_placement", "target", nx=True)
        self.child.assert_not_awaited()
