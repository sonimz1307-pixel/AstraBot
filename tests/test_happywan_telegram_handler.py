"""HappyWan Telegram confirmation -> atomic billing boundary -> real Redis enqueue.

The Telegram handler is extracted from main.py so this test does not import the
production application or initialize external services. Billing is an
idempotent local probe; Redis is the real isolated GitHub Actions service.
No Telegram API, KIE API, Supabase or paid generation is contacted.
"""
import ast
import asyncio
import copy
import hashlib
import json
import logging
import os
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import queue_redis


def _extract_main_functions(names, scope):
    source_path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    selected = []
    found = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            selected.append(node)
            found.add(node.name)
    missing = set(names) - found
    if missing:
        raise AssertionError(f"main.py functions not found: {sorted(missing)}")
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(source_path), "exec"), scope)
    return scope


class _BillingProbe:
    """Idempotent local substitute for the separately tested atomic billing RPC."""

    def __init__(self):
        self.calls = []
        self.debits = {}

    def prepare(self, user_id, request_id, amount, payload, *, origin):
        request_uuid = UUID(str(request_id))
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        ref_id = str(uuid5(
            NAMESPACE_URL,
            f"nabex:happywan:{origin}:{int(user_id)}:{request_uuid}",
        ))
        return {
            "user_id": int(user_id),
            "ref_id": ref_id,
            "amount": int(amount),
            "fingerprint": fingerprint,
            "model": str(payload["model"]),
            "resolution": str(payload["resolution"]).upper(),
            "origin": str(origin),
        }

    def charge(self, charge, *, meta=None):
        value = dict(charge)
        self.calls.append((value, dict(meta or {})))
        old = self.debits.get(value["ref_id"])
        if old is not None and old != value:
            raise AssertionError("same stable billing reference was reused with different data")
        self.debits.setdefault(value["ref_id"], value)
        return value["ref_id"]


class HappyWanTelegramHandlerE2ETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not os.getenv("REDIS_URL"):
            self.skipTest("REDIS_URL must point to the isolated GitHub Actions Redis service")
        await queue_redis._reset_redis_client()
        self.redis = await queue_redis.get_redis()
        await self.redis.ping()
        self.queue_name = "happywan-tg-confirm-ci-" + uuid4().hex
        self.job_id = ""

    async def asyncTearDown(self):
        try:
            if self.job_id:
                await self.redis.delete(
                    queue_redis._reliable_stream_key(self.queue_name),
                    queue_redis._reliable_dedupe_key(self.queue_name, self.job_id),
                    queue_redis._reliable_state_key(self.queue_name, self.job_id),
                )
        finally:
            await queue_redis._reset_redis_client()

    async def test_confirmation_charges_once_and_enqueues_once(self):
        user_id = 8181
        chat_id = 8181
        billing = _BillingProbe()
        send_required = AsyncMock(return_value=7001)
        send_message = AsyncMock(return_value=7002)
        clear_after_enqueue = AsyncMock(return_value=None)

        def tokens_for_seconds(*, resolution, duration, input_video_seconds=0, mode="auto", tier="standard"):
            rates = {"480P": 1, "720P": 2, "1080P": 4}
            output_seconds = input_video_seconds if mode == "edit" else (45 if duration == -1 else duration)
            return {"tokens": int(input_video_seconds + output_seconds) * rates[str(resolution).upper()]}

        def setting_int(settings, key, default, *, minimum=0, maximum=100000):
            try:
                value = int(float(settings.get(key, default)))
            except Exception:
                value = int(default)
            return max(int(minimum), min(int(maximum), value))

        scope = {
            "Any": Any,
            "Dict": Dict,
            "List": List,
            "Optional": Optional,
            "Tuple": Tuple,
            "asyncio": asyncio,
            "copy": copy,
            "hashlib": hashlib,
            "json": json,
            "logging": logging,
            "time": time,
            "uuid4": uuid4,
            "uuid5": uuid5,
            "UUID": UUID,
            "NAMESPACE_URL": NAMESPACE_URL,
            "_now": time.time,
            "HAPPYWAN_GENERATION_ENABLED": True,
            "HAPPYWAN_QUEUE_NAME": self.queue_name,
            "_HAPPYWAN_TELEGRAM_STANDARD_BACKEND": "toapis",
            "happywan_queue_conflicts": lambda _queue: [],
            "happywan_queue_redis_url_allowed": lambda: True,
            "happywan_tariff_summary": lambda: "480p — 1, 720p — 2, 1080p — 4 токена/сек",
            "normalize_happywan_duration": lambda value: int(float(value or 5)),
            "normalize_happywan_aspect_ratio": lambda value: str(value or "adaptive"),
            "normalize_happywan_resolution": lambda value: str(value or "720P").upper(),
            "happywan_tokens_for_seconds": tokens_for_seconds,
            "prepare_happywan_charge": billing.prepare,
            "charge_happywan_once": billing.charge,
            "HappyWanInsufficientBalance": type("HappyWanInsufficientBalance", (Exception,), {}),
            "HappyWanBillingUnconfirmed": type("HappyWanBillingUnconfirmed", (Exception,), {}),
            "load_happywan_task_id": lambda _ref: "",
            "is_happywan_provider_submission_started": lambda _ref: False,
            "mark_happywan_refund_pending": lambda *args, **kwargs: None,
            "mark_happywan_refund_reconciled": lambda *args, **kwargs: None,
            "refund_happywan_once": lambda *args, **kwargs: True,
            "enqueue_reliable_job": queue_redis.enqueue_reliable_job,
            "reliable_job_was_enqueued": queue_redis.reliable_job_was_enqueued,
            "_seedance_uses_kie_backend": lambda _settings: True,
            "_seedance_setting_int": setting_int,
            "_seedance_prompt_limit_from_settings": lambda _settings: 20000,
            "_busy_is_active": lambda _uid: False,
            "_busy_kind": lambda _uid: "",
            "_busy_start": lambda *args, **kwargs: None,
            "_busy_end": lambda *args, **kwargs: None,
            "_help_menu_for": lambda _uid: {"keyboard": []},
            "_topup_balance_inline_kb": lambda: {},
            "tg_send_message": send_message,
            "_seedance25_send_required": send_required,
            "_seedance_clear_session_after_enqueue": clear_after_enqueue,
            "_tg_index_confirmed_video_job": AsyncMock(return_value=None),
        }
        _extract_main_functions(
            {
                "_happywan_submission_ids",
                "_seedance25_draft_fingerprint",
                "_seedance25_confirmation_for_draft",
                "_seedance25_confirm_kb",
                "_seedance25_confirmation_matches_callback",
                "_seedance_start_generation_from_prompt",
            },
            scope,
        )

        state = {
            "mode": "seedance_t2v",
            "seedance_settings": {
                "provider_kind": "happywan",
                "happywan_mode": "text",
                "seedance_model": "happywan/video",
                "task_type": "happywan/video",
                "duration": 5,
                "resolution": "720P",
                "aspect_ratio": "16:9",
                "enable_audio": True,
            },
            "seedance_t2v": {"prompt": "A calm cinematic landscape"},
        }
        prompt = "A calm cinematic landscape"

        # Step 1: the bot shows the final price, but must not debit or enqueue.
        first = await scope["_seedance_start_generation_from_prompt"](
            chat_id, user_id, state, prompt, confirmed=False,
        )
        self.assertTrue(first["ok"])
        self.assertEqual(len(billing.calls), 0)
        self.assertEqual(len(billing.debits), 0)
        self.assertEqual(await self.redis.xlen(queue_redis._reliable_stream_key(self.queue_name)), 0)
        send_required.assert_awaited_once()

        confirmation = state["seedance25_confirmation"]
        nonce = str(confirmation["nonce"])
        quoted_tokens = int(confirmation["cost_tokens"])
        self.assertEqual(quoted_tokens, 10)
        keyboard = scope["_seedance25_confirm_kb"](
            quoted_tokens, confirmation_nonce=nonce,
        )
        callback_data = keyboard["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(scope["_seedance25_confirmation_matches_callback"](state, callback_data))
        self.assertFalse(scope["_seedance25_confirmation_matches_callback"](
            state, callback_data.rsplit(":", 1)[0] + ":999",
        ))

        self.job_id, expected_ref = scope["_happywan_submission_ids"](user_id, nonce)

        # Step 2: simulate the user's valid confirmation callback. This executes
        # the real Telegram handler through billing and the real Redis enqueue.
        confirmed = await scope["_seedance_start_generation_from_prompt"](
            chat_id, user_id, state, prompt, confirmed=True,
        )
        self.assertTrue(confirmed["ok"])
        self.assertEqual(len(billing.calls), 1)
        self.assertEqual(len(billing.debits), 1)
        self.assertIn(expected_ref, billing.debits)
        self.assertEqual(billing.debits[expected_ref]["amount"], quoted_tokens)
        self.assertEqual(billing.calls[0][1]["happywan_backend"], "toapis")
        self.assertTrue(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))
        stream_key = queue_redis._reliable_stream_key(self.queue_name)
        self.assertEqual(await self.redis.xlen(stream_key), 1)
        _, entry = (await self.redis.xrange(stream_key))[0]
        payload = entry.get("payload") or entry[b"payload"]
        self.assertEqual(json.loads(payload)["happywan_backend"], "toapis")

        # Step 3: a repeated callback with the same nonce is idempotent:
        # one debit and one Redis stream entry remain.
        replay = await scope["_seedance_start_generation_from_prompt"](
            chat_id, user_id, state, prompt, confirmed=True,
        )
        self.assertTrue(replay["ok"])
        self.assertEqual(len(billing.debits), 1)
        self.assertEqual(await self.redis.xlen(stream_key), 1)
        self.assertEqual(len(billing.calls), 2)
        self.assertEqual(billing.calls[0][0]["ref_id"], billing.calls[1][0]["ref_id"])
        self.assertTrue(await queue_redis.reliable_job_was_enqueued(
            queue_name=self.queue_name, job_id=self.job_id,
        ))


    async def test_staging_redis_guard_blocks_before_billing_or_queue(self):
        send_message = AsyncMock(return_value=7004)
        queue_conflicts = AsyncMock(return_value=[])
        prepare_charge = AsyncMock()
        charge = AsyncMock()
        enqueue = AsyncMock()

        scope = {
            "Any": Any,
            "Dict": Dict,
            "_now": time.time,
            "HAPPYWAN_GENERATION_ENABLED": True,
            "HAPPYWAN_QUEUE_NAME": "happywan",
            "happywan_queue_redis_url_allowed": lambda: False,
            "happywan_tariff_summary": lambda: "480p — 1, 720p — 2, 1080p — 4 токена/сек",
            "_help_menu_for": lambda _uid: {"keyboard": []},
            "tg_send_message": send_message,
            "happywan_queue_conflicts": queue_conflicts,
            "prepare_happywan_charge": prepare_charge,
            "charge_happywan_once": charge,
            "enqueue_reliable_job": enqueue,
        }
        _extract_main_functions({"_seedance_start_generation_from_prompt"}, scope)

        state = {
            "mode": "seedance_t2v",
            "seedance_settings": {
                "provider_kind": "happywan",
                "happywan_mode": "text",
            },
        }
        result = await scope["_seedance_start_generation_from_prompt"](
            8181, 8181, state, "must remain blocked", confirmed=True,
        )

        self.assertTrue(result["ok"])
        send_message.assert_awaited_once()
        self.assertIn("Redis", send_message.await_args.args[1])
        queue_conflicts.assert_not_called()
        prepare_charge.assert_not_called()
        charge.assert_not_called()
        enqueue.assert_not_called()


    async def test_generation_gate_blocks_before_billing_or_queue(self):
        send_message = AsyncMock(return_value=7003)
        queue_conflicts = AsyncMock(return_value=[])
        prepare_charge = AsyncMock()
        charge = AsyncMock()
        enqueue = AsyncMock()

        scope = {
            "Any": Any,
            "Dict": Dict,
            "_now": time.time,
            "HAPPYWAN_GENERATION_ENABLED": False,
            "happywan_tariff_summary": lambda: "480p — 1, 720p — 2, 1080p — 4 токена/сек",
            "_help_menu_for": lambda _uid: {"keyboard": []},
            "tg_send_message": send_message,
            "happywan_queue_conflicts": queue_conflicts,
            "prepare_happywan_charge": prepare_charge,
            "charge_happywan_once": charge,
            "enqueue_reliable_job": enqueue,
        }
        _extract_main_functions({"_seedance_start_generation_from_prompt"}, scope)

        state = {
            "mode": "seedance_t2v",
            "seedance_settings": {
                "provider_kind": "happywan",
                "happywan_mode": "text",
            },
        }
        result = await scope["_seedance_start_generation_from_prompt"](
            8181, 8181, state, "must remain blocked", confirmed=True,
        )

        self.assertTrue(result["ok"])
        send_message.assert_awaited_once()
        self.assertIn("токены не списываются", send_message.await_args.args[1])
        queue_conflicts.assert_not_called()
        prepare_charge.assert_not_called()
        charge.assert_not_called()
        enqueue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
