"""Bounded load test, disposable CI Redis only; no production sizing claim."""
import asyncio
import os
import time
import unittest
from uuid import uuid4

from seo_touch_redis_fixture import FixtureTouchStore, RETENTION_SECONDS, MAX_EVENT_AGE


@unittest.skipUnless(os.getenv("SEO_DISPOSABLE_REDIS_TEST") == "1", "isolated Redis opt-in only")
class LoadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis
        self.redis = Redis(host="127.0.0.1", port=16379, db=0, socket_timeout=1)
        await self.redis.ping()
        self.store = FixtureTouchStore(self.redis, secret=b"fixture-load-only-secret-" * 2,
                                       run_id=uuid4().hex)
        self.at = int((await self.redis.time())[0]) - 10

    async def asyncTearDown(self):
        async for key in self.redis.scan_iter(match=self.store.prefix + "*"):
            await self.redis.delete(key)
        await self.redis.aclose()

    async def bounded(self, items, fn):
        for start in range(0, len(items), 32):
            await asyncio.gather(*(fn(item) for item in items[start:start+32]))

    async def test_thousand_subjects_replay_and_erasure_under_load(self):
        users = [f"fixture-load-{i}" for i in range(1000)]
        before = (await self.redis.info("memory"))["used_memory"]
        begun = time.monotonic()

        async def first(u):
            self.assertEqual(await self.store.record(u, "video", self.at), "recorded")

        async def repeat(u):
            self.assertEqual(await self.store.record(u, "home", self.at+1), "unchanged")
            self.assertEqual(await self.store.record(u, "video", self.at), "unchanged")

        async def erase(u):
            await asyncio.gather(self.store.erase(u), self.store.record(u, "video", self.at))
            self.assertEqual(await self.store.record(u, "video", self.at), "erased_event")

        await self.bounded(users, first)
        await self.bounded(users, repeat)
        await self.bounded(users[:250], erase)

        async def verify(i):
            touch = await self.store.read(users[i])
            if i < 250:
                self.assertIsNone(touch)
                key = self.store._key(users[i]) + ":erased"
                ttl = await self.redis.pttl(key)
                self.assertGreater(ttl, 0)
                self.assertLessEqual(ttl, (MAX_EVENT_AGE+1)*1000)
            else:
                self.assertEqual((touch.at, touch.source), (self.at, "video"))
                self.assertEqual(await self.redis.pexpiretime(self.store._key(users[i])),
                                 (self.at+RETENTION_SECONDS)*1000)

        await self.bounded(list(range(1000)), verify)
        keys = [k async for k in self.redis.scan_iter(match=self.store.prefix + "*")]
        self.assertEqual(len(keys), 1000)
        after = (await self.redis.info("memory"))["used_memory"]
        memory = 0
        for start in range(0, len(keys), 32):
            memory += sum(await asyncio.gather(*(self.redis.memory_usage(k) for k in keys[start:start+32])))
        limit = (await self.redis.info("memory"))["maxmemory"]
        self.assertEqual(limit, 16*1024*1024)
        self.assertLess(after, limit)
        self.assertLess(memory, 2*1024*1024)
        print(f"SEO_FIXTURE_LOAD subjects=1000 erased=250 keys={len(keys)} "
              f"key_memory_bytes={memory} redis_before_bytes={before} "
              f"redis_after_bytes={after} elapsed_seconds={time.monotonic()-begun:.3f}",
              flush=True)
