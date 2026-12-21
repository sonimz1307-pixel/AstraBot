"""Disposable Redis tests for an explicit bounded synthetic collection run."""
import asyncio
import os
import unittest
from uuid import uuid4

from seo_touch_redis_fixture import GuardedFixtureTouchStore


@unittest.skipUnless(os.getenv("SEO_DISPOSABLE_REDIS_TEST") == "1", "isolated Redis opt-in only")
class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis
        self.redis = Redis(host="127.0.0.1", port=16379, db=0, socket_timeout=1)
        await self.redis.ping()
        self.store = GuardedFixtureTouchStore(self.redis, secret=b"fixture-guard-only-secret-" * 2,
                                              run_id=uuid4().hex)
        self.at = int((await self.redis.time())[0]) - 10
        await self.store.initialize(10)

    async def asyncTearDown(self):
        async for key in self.redis.scan_iter(match=self.store.prefix + "*"):
            await self.redis.delete(key)
        await self.redis.aclose()

    async def used(self):
        return int(await self.redis.hget(self.store.control_key, "admitted"))

    async def test_default_off_no_allocation(self):
        self.assertEqual(await self.store.record("fixture-a", "video", self.at), "disabled")
        self.assertEqual(await self.used(), 0)
        self.assertIsNone(await self.store.read("fixture-a"))

    async def test_concurrent_hard_admission_cap(self):
        await self.store.set_enabled(True)
        results = await asyncio.gather(*(self.store.record(f"fixture-{i}", "video", self.at)
                                         for i in range(48)))
        self.assertEqual(results.count("recorded"), 10)
        self.assertEqual(results.count("capacity"), 38)
        self.assertEqual(await self.used(), 10)
        keys = [k async for k in self.redis.scan_iter(match=self.store.prefix+"*")]
        self.assertEqual(len(keys), 11)

    async def test_duplicate_does_not_consume_slot(self):
        await self.store.set_enabled(True)
        await self.store.record("fixture-a", "video", self.at)
        await self.store.record("fixture-a", "video", self.at)
        await self.store.record("fixture-a", "home", self.at)
        self.assertEqual(await self.used(), 1)

    async def test_disable_keeps_erasure_available(self):
        await self.store.set_enabled(True)
        await self.store.record("fixture-a", "video", self.at)
        await self.store.set_enabled(False)
        self.assertTrue(await self.store.erase("fixture-a"))
        self.assertIsNone(await self.store.read("fixture-a"))
        self.assertEqual(await self.store.record("fixture-b", "home", self.at), "disabled")
        await self.store.set_enabled(True)
        self.assertEqual(await self.store.record("fixture-a", "video", self.at), "erased_event")
        self.assertEqual(await self.used(), 1)

    async def test_full_budget_does_not_block_known_erasure(self):
        await self.store.set_enabled(True)
        for i in range(10):
            await self.store.record(f"fixture-{i}", "video", self.at)
        self.assertTrue(await self.store.erase("fixture-0"))
        self.assertFalse(await self.store.erase("fixture-unknown"))
        self.assertEqual(await self.store.record("fixture-unknown", "video", self.at), "capacity")
        self.assertEqual(await self.store.record("fixture-0", "video", self.at), "erased_event")
        self.assertEqual(await self.used(), 10)

    async def test_no_recycling_after_missing_touch(self):
        await self.store.set_enabled(True)
        await self.store.record("fixture-a", "video", self.at)
        await self.redis.delete(self.store._key("fixture-a"))
        await self.store.record("fixture-a", "video", self.at)
        self.assertEqual(await self.used(), 2)

    async def test_missing_control_fails_closed(self):
        await self.store.set_enabled(True)
        await self.redis.delete(self.store.control_key)
        with self.assertRaises(Exception):
            await self.store.record("fixture-a", "video", self.at)
        with self.assertRaises(ValueError):
            await self.store.set_enabled(True)
        self.assertIsNone(await self.store.read("fixture-a"))

    async def test_invalid_budget_rejected(self):
        for cap in (True, 0, 10001, -1):
            with self.assertRaises(ValueError):
                await self.store.initialize(cap)
        with self.assertRaises(ValueError):
            await self.store.initialize(10)
        await self.redis.hset(self.store.control_key, "admitted", "999")
        with self.assertRaises(Exception):
            await self.store.record("fixture-a", "video", self.at)
        self.assertIsNone(await self.store.read("fixture-a"))
