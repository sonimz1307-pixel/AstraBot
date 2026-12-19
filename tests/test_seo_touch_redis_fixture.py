"""Requires an explicitly started disposable local Redis 7 test instance."""
import asyncio
import os
import unittest
from uuid import uuid4

from seo_touch_redis_fixture import FixtureTouchStore, RETENTION_SECONDS, MAX_EVENT_AGE


@unittest.skipUnless(os.getenv("SEO_DISPOSABLE_REDIS_TEST") == "1", "isolated Redis opt-in only")
class RedisFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis
        # Fixed loopback endpoint, never environment-provided service URL.
        self.redis = Redis(host="127.0.0.1", port=16379, db=0, socket_timeout=1)
        for _ in range(20):
            try:
                await self.redis.ping()
                break
            except Exception:
                await asyncio.sleep(.2)
        else:
            self.fail("disposable Redis unavailable")
        self.run_id = uuid4().hex
        self.secret = b"synthetic-only-test-secret-32-bytes!"
        self.store = FixtureTouchStore(self.redis, secret=self.secret, run_id=self.run_id)
        self.now = int((await self.redis.time())[0])
        self.at = self.now - 10

    async def asyncTearDown(self):
        # Delete only the generated fixture run namespace, never FLUSHDB.
        async for key in self.redis.scan_iter(match=self.store.prefix + "*"):
            await self.redis.delete(key)
        await self.redis.aclose()

    async def test_first_touch_and_privacy(self):
        self.assertEqual(await self.store.record("fixture-alpha", "models", self.at), "recorded")
        touch = await self.store.read("fixture-alpha")
        self.assertEqual((touch.at, touch.source), (self.at, "models"))
        keys = [k async for k in self.redis.scan_iter(match=self.store.prefix + "*")]
        self.assertEqual(len(keys), 1)
        self.assertNotIn(b"fixture-alpha", keys[0])
        self.assertNotIn(b"fixture-alpha", await self.redis.get(keys[0]))
        self.assertEqual(await self.redis.expiretime(keys[0]), self.at + RETENTION_SECONDS)

    async def test_later_and_duplicate_do_not_refresh(self):
        key = self.store._key("fixture-a")
        await self.store.record("fixture-a", "video", self.at)
        expiry = await self.redis.expiretime(key)
        self.assertEqual(await self.store.record("fixture-a", "video", self.at), "unchanged")
        self.assertEqual(await self.store.record("fixture-a", "home", self.at + 1), "unchanged")
        self.assertEqual(await self.redis.expiretime(key), expiry)
        self.assertEqual((await self.store.read("fixture-a")).source, "video")

    async def test_earlier_event_shortens_expiry(self):
        await self.store.record("fixture-a", "home", self.at)
        await self.store.record("fixture-a", "video", self.at - 5)
        self.assertEqual((await self.store.read("fixture-a")).source, "video")
        self.assertEqual(await self.redis.expiretime(self.store._key("fixture-a")),
                         self.at - 5 + RETENTION_SECONDS)

    async def test_concurrent_ties_are_ambiguous(self):
        await asyncio.gather(*[self.store.record("fixture-a", s, self.at)
                               for s in ("models", "video", "models", "home") * 12])
        touch = await self.store.read("fixture-a")
        self.assertIsNone(touch.source)
        self.assertEqual(set(touch.sources), {"models", "video", "home"})
        self.assertEqual(await self.redis.expiretime(self.store._key("fixture-a")),
                         self.at + RETENTION_SECONDS)

    async def test_earliest_replaces_later_tie(self):
        for s in ("models", "home"):
            await self.store.record("fixture-a", s, self.at)
        await self.store.record("fixture-a", "video", self.at - 1)
        self.assertEqual((await self.store.read("fixture-a")).sources, ("video",))

    async def test_outside_window(self):
        for at in (self.now - MAX_EVENT_AGE - 2, self.now + 3600):
            self.assertEqual(await self.store.record("fixture-a", "home", at), "outside_window")
        self.assertIsNone(await self.store.read("fixture-a"))

    async def test_expiry_preserved_when_shortened(self):
        await self.store.record("fixture-a", "home", self.at)
        key = self.store._key("fixture-a")
        await self.redis.pexpire(key, 1000)
        expiry = await self.redis.pexpiretime(key)
        await self.store.record("fixture-a", "video", self.at)
        self.assertEqual(await self.redis.pexpiretime(key), expiry)
        # Allow bounded scheduling jitter; the exact deadline assertion above
        # catches even a subsecond extension.
        for _ in range(40):
            if await self.store.read("fixture-a") is None:
                break
            await asyncio.sleep(.05)
        else:
            self.fail("fixture touch did not expire")

    async def test_erase_only_subject(self):
        await self.store.record("fixture-a", "home", self.at)
        await self.store.record("fixture-b", "home", self.at)
        self.assertTrue(await self.store.erase("fixture-a"))
        self.assertFalse(await self.store.erase("fixture-a"))
        self.assertIsNone(await self.store.read("fixture-a"))
        self.assertIsNotNone(await self.store.read("fixture-b"))

    async def test_namespace_and_secret_isolation(self):
        other = FixtureTouchStore(self.redis, secret=b"x"*32, run_id=self.run_id)
        self.assertNotEqual(self.store._key("fixture-a"), other._key("fixture-a"))
        await self.store.record("fixture-a", "home", self.at)
        self.assertIsNone(await other.read("fixture-a"))

    async def test_reject_live_and_invalid_inputs(self):
        for subject in ("123456", "telegram:123", "fixture-", "fixture-Email@example"):
            with self.subTest(subject=subject), self.assertRaises(ValueError):
                await self.store.record(subject, "home", self.at)
        with self.assertRaises(ValueError):
            await self.store.record("fixture-a", "referral", self.at)
        with self.assertRaises(ValueError):
            await self.store.record("fixture-a", "home", True)

    async def test_corrupt_state_fails_closed(self):
        key = self.store._key("fixture-a")
        await self.redis.set(key, "corrupt")
        with self.assertRaises(ValueError):
            await self.store.read("fixture-a")
        with self.assertRaises(Exception):
            await self.store.record("fixture-a", "home", self.at)
        self.assertEqual(await self.redis.get(key), b"corrupt")
        await self.redis.set(key, f"{self.at}:1")
        with self.assertRaises(ValueError):
            await self.store.read("fixture-a")

    async def test_failure_does_not_invent_data(self):
        class Broken:
            async def eval(self, *args):
                raise ConnectionError("synthetic outage")
        store = FixtureTouchStore(Broken(), secret=self.secret, run_id=self.run_id)
        with self.assertRaises(ConnectionError):
            await store.record("fixture-a", "home", self.at)


    async def test_erased_event_cannot_recreate_touch(self):
        await self.store.record("fixture-a", "video", self.at)
        await self.store.erase("fixture-a")
        self.assertEqual(await self.store.record("fixture-a", "video", self.at), "erased_event")
        self.assertIsNone(await self.store.read("fixture-a"))

    async def test_erase_without_touch_blocks_delayed_event(self):
        self.assertFalse(await self.store.erase("fixture-a"))
        self.assertEqual(await self.store.record("fixture-a", "home", self.at), "erased_event")
        self.assertIsNone(await self.store.read("fixture-a"))

    async def test_erasure_cutoff_has_bounded_non_sliding_expiry(self):
        await self.store.record("fixture-a", "home", self.at)
        await self.store.erase("fixture-a")
        key = self.store._key("fixture-a") + ":erased"
        cutoff = int(await self.redis.get(key))
        expiry = await self.redis.pexpiretime(key)
        self.assertEqual(expiry, (cutoff + MAX_EVENT_AGE + 1) * 1000)
        self.assertLess(MAX_EVENT_AGE + 1, RETENTION_SECONDS)
        self.assertFalse(await self.store.erase("fixture-a"))
        self.assertEqual(await self.redis.pexpiretime(key), expiry)
        self.assertIsNone(await self.redis.get(self.store._key("fixture-a")))

    async def test_concurrent_replay_and_erasure(self):
        await self.store.record("fixture-a", "video", self.at)
        await asyncio.gather(self.store.erase("fixture-a"),
            *[self.store.record("fixture-a", "video", self.at) for _ in range(32)])
        self.assertIsNone(await self.store.read("fixture-a"))
        self.assertEqual(await self.store.record("fixture-a", "home", self.at), "erased_event")

    async def test_new_event_after_cutoff_does_not_restore_old_source(self):
        await self.store.record("fixture-a", "video", self.at)
        await self.store.erase("fixture-a")
        key = self.store._key("fixture-a") + ":erased"
        cutoff = int(await self.redis.get(key))
        for _ in range(40):
            now = int((await self.redis.time())[0])
            if now > cutoff:
                break
            await asyncio.sleep(.05)
        else:
            self.fail("Redis clock did not advance")
        self.assertEqual(await self.store.record("fixture-a", "home", now), "recorded")
        self.assertEqual(await self.store.record("fixture-a", "video", self.at), "erased_event")
        self.assertEqual((await self.store.read("fixture-a")).source, "home")

    async def test_corrupt_erasure_state_rejects_replay(self):
        key = self.store._key("fixture-a") + ":erased"
        await self.redis.set(key, "corrupt", ex=60)
        with self.assertRaises(Exception):
            await self.store.record("fixture-a", "home", self.at)
        self.assertIsNone(await self.store.read("fixture-a"))
