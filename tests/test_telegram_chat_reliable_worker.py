"""Regression tests for Telegram AI chat reliable queue fences and ACK ownership."""
import ast
import asyncio
import json
import os
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def eval(self, script, numkeys, *args):
        lock_key, state_key, *argv = args
        owner = argv[0]
        if self.values.get(lock_key) != owner:
            return -1 if "EXISTS" in script or "current.phase" in script else 0

        if "EXISTS" in script:
            if state_key in self.values:
                return 0
            self.values[state_key] = argv[1]
            return 1

        if "current.phase == 'submitting'" in script:
            raw = self.values.get(state_key)
            if raw is None:
                return 0
            current = json.loads(raw)
            if current.get("phase") == "submitting":
                self.values[state_key] = argv[1]
                return 1
            if current.get("phase") == "answer_saved" and current.get("answer") == argv[2]:
                return 1
            return 0

        self.values[state_key] = argv[1]
        return 1


def _load_state_helpers(redis):
    source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {
        "_ChatLockLease",
        "_tg_chat_job_state_key",
        "_get_tg_chat_job_state",
        "_write_tg_chat_job_state",
        "_claim_tg_chat_provider_submission",
        "_save_tg_chat_answer",
    }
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
        "Any": Any,
        "Dict": Dict,
        "Optional": Optional,
        "asyncio": asyncio,
        "dataclass": dataclass,
        "json": json,
        "time": __import__("time"),
        "TG_CHAT_JOB_STATE_PREFIX": "astrabot:tgchat:job",
        "TG_CHAT_JOB_STATE_TTL_SEC": 259200,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT / "worker_chat.py"), "exec"), namespace)
    lock_key = "astrabot:lock:tgchat:1:2"
    redis.values[lock_key] = "owner-a"
    lease = namespace["_ChatLockLease"](redis, lock_key, "owner-a", asyncio.Event())
    return namespace, lease


class TelegramChatSubmissionFenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_fence_is_claimed_only_once(self):
        redis = FakeRedis()
        ns, lease = _load_state_helpers(redis)

        self.assertTrue(await ns["_claim_tg_chat_provider_submission"](lease, "job-1"))
        self.assertFalse(await ns["_claim_tg_chat_provider_submission"](lease, "job-1"))
        state = await ns["_get_tg_chat_job_state"](lease, "job-1")
        self.assertEqual(state["phase"], "submitting")

    async def test_saved_answer_can_be_recovered_without_new_submission(self):
        redis = FakeRedis()
        ns, lease = _load_state_helpers(redis)

        await ns["_claim_tg_chat_provider_submission"](lease, "job-2")
        saved = await ns["_save_tg_chat_answer"](
            lease, "job-2", answer="answer", memory_user="question", model_actual="claude-sonnet-5"
        )
        self.assertEqual(saved["phase"], "answer_saved")
        self.assertFalse(await ns["_claim_tg_chat_provider_submission"](lease, "job-2"))
        recovered = await ns["_get_tg_chat_job_state"](lease, "job-2")
        self.assertEqual(recovered["answer"], "answer")
        self.assertEqual(recovered["memory_user"], "question")

    async def test_old_worker_cannot_save_after_lock_ownership_changes(self):
        redis = FakeRedis()
        ns, lease = _load_state_helpers(redis)

        await ns["_claim_tg_chat_provider_submission"](lease, "job-3")
        redis.values[lease.key] = "owner-b"
        with self.assertRaisesRegex(RuntimeError, "persisted safely"):
            await ns["_save_tg_chat_answer"](
                lease, "job-3", answer="answer", memory_user="question", model_actual="gpt"
            )


def _load_reliable_worker(dequeue, handler, touch, ack, heartbeat):
    source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = _function(tree, "_tg_chat_reliable_worker_slot")
    namespace = {
        "Any": Any,
        "Dict": Dict,
        "Optional": Optional,
        "asyncio": asyncio,
        "os": os,
        "uuid": __import__("uuid"),
        "dequeue_reliable_job": dequeue,
        "_handle": handler,
        "touch_reliable_job": touch,
        "ack_reliable_job": ack,
        "_tg_chat_reliable_lease_heartbeat": heartbeat,
        "_job_kind": lambda job: str(job.get("kind") or "").strip().lower(),
        "TG_CHAT_RELIABLE_STALE_SEC": 300,
        "print": lambda *args, **kwargs: None,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / "worker_chat.py"), "exec"), namespace)
    return namespace["_tg_chat_reliable_worker_slot"]


class TelegramChatReliableWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def _run_one(self, *, handler_result=True, heartbeat_lost=False):
        job = {"job_id": "job-1", "kind": "tg_ai_chat"}
        dequeues = iter([job, asyncio.CancelledError()])

        async def dequeue(**kwargs):
            value = next(dequeues)
            if isinstance(value, BaseException):
                raise value
            return value

        async def heartbeat(queue_name, current_job, stop):
            if heartbeat_lost:
                raise RuntimeError("lease lost")
            await stop.wait()

        handler = AsyncMock(return_value=handler_result)
        touch = AsyncMock(return_value=True)
        ack = AsyncMock(return_value=True)
        worker = _load_reliable_worker(dequeue, handler, touch, ack, heartbeat)

        with self.assertRaises(asyncio.CancelledError):
            await worker("tg_chat_test", 0)
        return handler, touch, ack

    async def test_terminal_handler_result_is_acked_only_after_lease_check(self):
        handler, touch, ack = await self._run_one(handler_result=True)
        handler.assert_awaited_once()
        touch.assert_awaited_once()
        ack.assert_awaited_once()

    async def test_nonterminal_handler_result_remains_pending(self):
        handler, touch, ack = await self._run_one(handler_result=False)
        handler.assert_awaited_once()
        touch.assert_not_awaited()
        ack.assert_not_awaited()

    async def test_lost_lease_cancels_handler_and_never_acks(self):
        handler, touch, ack = await self._run_one(handler_result=True, heartbeat_lost=True)
        handler.assert_awaited_once()
        touch.assert_not_awaited()
        ack.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
