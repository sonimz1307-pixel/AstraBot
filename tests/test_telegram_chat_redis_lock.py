"""Regression tests for Telegram AI chat Redis lock renewal and ownership."""
import ast
import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]


def _load_lock_helpers(redis):
    source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {"_ChatLockLease", "_redis_lock_heartbeat", "_redis_lock", "_assert_chat_lock_owned"}
    nodes = [
        node for node in tree.body
        if (
            isinstance(node, ast.ClassDef) and node.name in names
        ) or (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
        )
    ]
    assert {node.name for node in nodes} == names
    namespace = {
        "asyncio": asyncio,
        "Any": Any,
        "dataclass": __import__("dataclasses").dataclass,
        "asynccontextmanager": asynccontextmanager,
        "uuid": SimpleNamespace(uuid4=lambda: "test-owner"),
        "time": SimpleNamespace(time=lambda: 100.0),
        "get_redis": AsyncMock(return_value=redis),
        "CHAT_USER_LOCK_TTL_SEC": 30,
        "CHAT_USER_LOCK_HEARTBEAT_SEC": 0.01,
        "CHAT_USER_LOCK_WAIT_SEC": 0.001,
        "CHAT_USER_LOCK_MAX_WAIT_SEC": 0.1,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT / "worker_chat.py"), "exec"), namespace)
    return namespace


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.refresh_calls = 0
        self.release_calls = 0
        self.refreshed_ttls = []
        self.renewed_twice = asyncio.Event()
        self.replace_owner_on_refresh = False

    async def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def eval(self, script, numkeys, key, *args):
        owner = args[0]
        if "EXPIRE" in script:
            self.refresh_calls += 1
            if self.replace_owner_on_refresh:
                self.values[key] = "new-owner"
                return 0
            if self.values.get(key) != owner:
                return 0
            self.refreshed_ttls.append(int(args[1]))
            if len(self.refreshed_ttls) == 2:
                self.renewed_twice.set()
            return 1
        if "DEL" in script:
            self.release_calls += 1
            if self.values.get(key) == owner:
                del self.values[key]
                return 1
            return 0
        raise AssertionError("Unexpected Redis Lua script")


class TelegramChatRedisLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_chat_renews_lock_and_releases_owned_key(self):
        redis = FakeRedis()
        ns = _load_lock_helpers(redis)

        async with ns["_redis_lock"]("tgchat:11:22") as lease:
            await asyncio.wait_for(redis.renewed_twice.wait(), timeout=2)
            self.assertFalse(lease.lost.is_set())
            self.assertGreaterEqual(redis.refresh_calls, 2)
            self.assertEqual(redis.refreshed_ttls, [30] * redis.refresh_calls)

        self.assertEqual(redis.values, {})
        self.assertEqual(redis.release_calls, 1)

    async def test_lost_lock_is_reported_and_new_owner_is_not_deleted(self):
        redis = FakeRedis()
        redis.replace_owner_on_refresh = True
        ns = _load_lock_helpers(redis)

        with self.assertRaisesRegex(RuntimeError, "прервана"):
            async with ns["_redis_lock"]("tgchat:11:22") as lease:
                await asyncio.wait_for(lease.lost.wait(), timeout=2)
                self.assertTrue(lease.lost.is_set())
                ns["_assert_chat_lock_owned"](lease)

        self.assertEqual(redis.values, {"astrabot:lock:tgchat:11:22": "new-owner"})

    async def test_release_does_not_delete_a_replacement_owner(self):
        redis = FakeRedis()
        ns = _load_lock_helpers(redis)

        async with ns["_redis_lock"]("tgchat:11:22"):
            redis.values["astrabot:lock:tgchat:11:22"] = "new-owner"

        self.assertEqual(redis.values, {"astrabot:lock:tgchat:11:22": "new-owner"})
        self.assertEqual(redis.release_calls, 1)


if __name__ == "__main__":
    unittest.main()
