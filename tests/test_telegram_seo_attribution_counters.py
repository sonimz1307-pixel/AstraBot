import ast
import os
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from telegram_seo_counters import count_seo_start, read_seo_counts, event_bucket, PREFIX
from telegram_seo_attribution import SEO_SOURCES

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
UPDATE = {"update_id": 12345, "message": {"date": int(NOW.timestamp())}}


class TestCounters(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_default(self):
        factory = AsyncMock()
        with patch.dict(os.environ, {"NABEX_SEO_COUNTERS_ENABLED": ""}):
            self.assertFalse(await count_seo_start("video", UPDATE, logger=Mock(),
                                                   redis_factory=factory, now=NOW))
        factory.assert_not_awaited()

    @patch.dict(os.environ, {"NABEX_SEO_COUNTERS_ENABLED": "1"})
    async def test_write_and_duplicate(self):
        redis = Mock()
        redis.eval = AsyncMock(side_effect=[1, 0])
        factory = AsyncMock(return_value=redis)
        for expected in (True, False):
            self.assertEqual(await count_seo_start("video", UPDATE, logger=Mock(),
                                redis_factory=factory, now=NOW), expected)
        first, second = redis.eval.await_args_list
        self.assertEqual(first, second)
        args = first.args
        self.assertEqual(args[2:4], (PREFIX + ":seen:2026-12-18",
                                     PREFIX + ":day:2026-12-18"))
        self.assertEqual(len(args[4]), 64)
        self.assertEqual(args[5], "video")
        self.assertNotIn("12345", args[2:6])

    @patch.dict(os.environ, {"NABEX_SEO_COUNTERS_ENABLED": "1"})
    async def test_redis_failure_is_nonfatal(self):
        logger = Mock()
        self.assertFalse(await count_seo_start("video", UPDATE, logger=logger,
            redis_factory=AsyncMock(side_effect=RuntimeError("secret")), now=NOW))
        logger.warning.assert_called_once_with("nabex_seo_counter unavailable")

    @patch.dict(os.environ, {"NABEX_SEO_COUNTERS_ENABLED": "1"})
    async def test_invalid_inputs(self):
        factory = AsyncMock()
        for source, update in (("bad", UPDATE), ("video", {}),
            ("video", {"update_id": True, "message": UPDATE["message"]}),
            ("video", {"update_id": 1, "message": {"date": int((NOW-timedelta(days=8)).timestamp())}})):
            self.assertFalse(await count_seo_start(source, update, logger=Mock(),
                                                   redis_factory=factory, now=NOW))
        factory.assert_not_awaited()

    async def test_aggregate(self):
        pipe = Mock()
        pipe.execute = AsyncMock(return_value=[{}]*28 + [{b"video": b"2"}, {"video": "1", "home": "1", "bad": "100"}])
        redis = Mock()
        redis.pipeline.return_value = pipe
        result = await read_seo_counts(redis_factory=AsyncMock(return_value=redis), now=NOW)
        self.assertEqual(result["total"], 4)
        self.assertEqual(result["sources"]["video"], 3)
        self.assertEqual(set(result["sources"]), SEO_SOURCES)
        self.assertEqual(result["days_with_events"], 2)
        self.assertEqual(pipe.hgetall.call_count, 30)
        self.assertFalse(result["historical_backfill"])

    async def test_read_error_propagates(self):
        with self.assertRaises(RuntimeError):
            await read_seo_counts(redis_factory=AsyncMock(side_effect=RuntimeError()), now=NOW)


class FakeHTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail


class TestAdminRoute(unittest.IsolatedAsyncioTestCase):
    def build(self, auth, read):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "app/routers/admin_top.py").read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "admin_seo_starts")
        node.decorator_list = []
        node.args.defaults = [ast.Constant(value=None)]
        for arg in node.args.args:
            arg.annotation = None
        ns = {"_require_admin": auth, "read_seo_counts": read, "HTTPException": FakeHTTPException}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), "<route>", "exec"), ns)
        return ns["admin_seo_starts"]

    async def test_denied_before_redis(self):
        read = AsyncMock()
        route = self.build(Mock(side_effect=FakeHTTPException(403, "forbidden")), read)
        with self.assertRaises(FakeHTTPException) as ctx:
            await route(Mock())
        self.assertEqual(ctx.exception.status_code, 403)
        read.assert_not_awaited()

    async def test_authorized_and_failure(self):
        route = self.build(Mock(), AsyncMock(return_value={"ok": True}))
        self.assertEqual(await route(Mock()), {"ok": True})
        route = self.build(Mock(), AsyncMock(side_effect=RuntimeError("secret")))
        with self.assertRaises(FakeHTTPException) as ctx:
            await route(Mock())
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertNotIn("secret", ctx.exception.detail)


@unittest.skipUnless(os.getenv("SEO_TEST_REDIS_URL"), "isolated Redis CI only")
class TestRealRedis(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_concurrent_duplicate_and_ttl(self):
        import asyncio
        import redis.asyncio as redis
        client = redis.from_url(os.environ["SEO_TEST_REDIS_URL"])
        factory = AsyncMock(return_value=client)
        now = datetime.now(timezone.utc)
        update = {"update_id": 987654, "message": {"date": int(now.timestamp())}}
        day = now.date().isoformat()
        keys = [PREFIX + ":seen:" + day, PREFIX + ":day:" + day]
        try:
            await client.delete(*keys)
            with patch.dict(os.environ, {"NABEX_SEO_COUNTERS_ENABLED": "1"}):
                result = await asyncio.gather(*[count_seo_start("video", update,
                    logger=Mock(), redis_factory=factory, now=now) for _ in range(10)])
            self.assertEqual(sum(result), 1)
            counts = await read_seo_counts(redis_factory=factory, now=now)
            self.assertEqual(counts["sources"]["video"], 1)
            for key in keys:
                self.assertGreater(await client.ttl(key), 0)
        finally:
            await client.delete(*keys)
            await client.aclose()
