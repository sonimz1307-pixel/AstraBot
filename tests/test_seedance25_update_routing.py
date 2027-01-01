"""Telegram update routing with offline Redis, Telegram and handler boundaries."""
import ast
import asyncio
import copy
import hashlib
import json
import os
import re
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import seedance26
from queue_redis import TELEGRAM_VIDEO_REPEAT_STATE
from seedance_25_kie import (
    normalize_seedance25_duration,
    seedance25_prompt_length,
    seedance25_resolution_from_model,
    seedance25_tokens_for_run,
)


ROOT = Path(__file__).resolve().parents[1]


def definitions(filename, names):
    tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if getattr(node, "name", "") in names.split()]
    assert len(nodes) == len(names.split())
    return compile(ast.Module(nodes, type_ignores=[]), filename, "exec")


ROUTER = definitions("main.py", """
    process_telegram_update _telegram_update_actor _telegram_update_message_marker
    _seedance25_update_needs_shared_lookup _seedance25_update_is_reset _seedance25_webapp_selection
    _seedance25_selection _telegram_message_text _telegram_rich_message_to_plain
    _normalize_btn_text _tg_main_menu_button_alias _is_nav_or_menu_text _ensure_state _get_user_key _seedance25_is_active
    _seedance25_acquire_draft_update_lock _seedance25_restore_shared_draft _seedance25_apply_shared_draft
    _seedance25_matches_reference_replacement
    _forget_processed_message_for_retry _TelegramDraftRoutingError _Seedance25DraftRestoreError
    _Seedance25DraftPersistenceError
""")
LOCK = definitions("queue_redis.py", "try_lock_seedance25_draft _seedance25_draft_key _generation_lock_key")
WORKER = definitions("worker_tg_update.py", "_handle_job")
CONFIRMATION = definitions("main.py", """
    _seedance25_confirm_kb _seedance25_confirmation_matches_callback _seedance25_draft_fingerprint
    _seedance25_confirmation_for_draft _seedance_start_generation_from_prompt
""")
REPEAT = definitions("main.py", """
    _seedance25_open_completed_job _seedance_restore_submission_snapshot
    _seedance_prompt_collect_kb _seedance_prompt_state_key _seedance_prompt_text_from_state
""")


def message(**fields):
    return {"update_id": 42, "message": {"chat": {"id": 8}, "from": {"id": 9}, "message_id": 6, **fields}}


def snapshot():
    return {"mode": "seedance_omni", "seedance_settings": {"provider_kind": "seedance25"},
            "context": {"prompt": "keep my prompt", "image_file_ids": ["frame"]}, "saved_at": time.time()}


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.s = dict(globals(), STATE={}, PROCESSED_MESSAGES={}, logging=Mock(), _now=time.time,
                      _LOCK_PREFIX="lock", _SEEDANCE25_DRAFT_PREFIX="draft",
                      SEEDANCE25_DRAFT_IO_TIMEOUT_SECONDS=1, SEEDANCE25_DRAFT_LOCK_WAIT_SECONDS=0.1,
                      get_redis=AsyncMock(return_value=self.client), load_seedance25_draft=AsyncMock(return_value=None),
                      _seedance25_save_shared_draft=AsyncMock(), _seedance25_clear_shared_draft=AsyncMock(),
                      _seedance25_release_draft_update_lock=AsyncMock(), _seedance25_send_required=AsyncMock(),
                      _help_menu_for=Mock(), _process_telegram_update_impl=AsyncMock(return_value={"ok": True}),
                      TG_UPDATE_MAX_ATTEMPTS=3)
        for code in (LOCK, ROUTER, WORKER):
            exec(code, self.s)
        self.run_update = self.s["process_telegram_update"]
        self.dispatch = self.s["_process_telegram_update_impl"]
        self.notice = self.s["_seedance25_send_required"]
        self.release = self.s["_seedance25_release_draft_update_lock"]

    async def test_completed_seedance_repeat_is_bound_to_owner_and_job(self):
        prior = {
            "ts": time.time(), "job_id": "old-job", "mode": "seedance_omni",
            "settings": {"provider_kind": "seedance25", "seedance_model": "seedance25-720p"},
            "context": {"prompt_parts": ["original prompt"], "video_file_ids": ["original-video"]},
        }
        persisted = {"terminal": "completed", "repeat_owner": [8, 9], "recovery_snapshot": prior}
        quote = AsyncMock(return_value={"ok": True})
        send = AsyncMock()
        scope = dict(
            globals(), _now=time.time, SEEDANCE_RECOVERY_TTL_SECONDS=3600, SEEDANCE25_QUEUE_NAME="isolated",
            get_reliable_job_state=AsyncMock(return_value=persisted),
            _seedance_start_generation_from_prompt=quote, _seedance25_send_required=send,
        )
        exec(REPEAT, scope)
        open_job = scope["_seedance25_open_completed_job"]
        draft = {"mode": "chat", "seedance25_confirmation": {"nonce": "old-nonce"}}
        original = copy.deepcopy(draft)
        await open_job(8, 10, draft, "seedance25_again:run:old-job")
        await open_job(8, 9, draft, "seedance25_again:run:other-job")
        self.assertEqual(draft, original)
        quote.assert_not_awaited()

        await open_job(8, 9, draft, "seedance25_again:edit:old-job")
        quote.assert_not_awaited()
        buttons = send.await_args.kwargs["reply_markup"]["inline_keyboard"]
        nonce = draft["seedance_omni"]["reference_replacement_nonce"]
        self.assertIn(f"seedance_refs:replace:{nonce}", [item["callback_data"] for row in buttons for item in row])
        await open_job(8, 9, draft, "seedance25_again:edit:old-job")
        self.assertNotEqual(draft["seedance_omni"]["reference_replacement_nonce"], nonce)
        draft["seedance_omni"]["video_file_ids"].clear()
        await open_job(8, 9, draft, "seedance25_again:run:old-job")
        quote.assert_awaited_once_with(8, 9, draft, "original prompt", confirmed=False)
        self.assertEqual(draft["seedance_omni"]["video_file_ids"], ["original-video"])
        self.assertNotIn("seedance25_confirmation", draft)
        self.assertNotIn("reference_replacement_nonce", draft["seedance_omni"])

        prior["ts"] = time.time() - 7200
        await open_job(8, 9, draft, "seedance25_again:run:old-job")
        self.assertEqual(quote.await_count, 1)

    async def test_completed_video_repeat_restores_model_and_asks_for_a_new_quote(self):
        for model in ("wan3", "happywan"):
            with self.subTest(model=model):
                prior = {
                    "ts": time.time(), "job_id": "old-job", "mode": "seedance_omni",
                    "settings": {"provider_kind": model},
                    "context": {"prompt_parts": ["original prompt"], "video_file_ids": ["original-video"]},
                }
                stored = {"terminal": "completed", "repeat_owner": [8, 9], "recovery_snapshot": prior}
                quote = AsyncMock(return_value={"ok": True})
                send = AsyncMock()
                scope = dict(
                    globals(), _now=time.time, SEEDANCE_RECOVERY_TTL_SECONDS=3600,
                    get_reliable_job_state=AsyncMock(return_value=stored),
                    _seedance_start_generation_from_prompt=quote, _seedance25_send_required=send,
                )
                exec(REPEAT, scope)
                repeat = scope["_seedance25_open_completed_job"]
                state = {"mode": "chat"}
                await repeat(8, 10, state, "video_again:run:old-job")
                self.assertEqual(state, {"mode": "chat"})
                quote.assert_not_awaited()
                await repeat(8, 9, state, "video_again:edit:old-job")
                quote.assert_not_awaited()
                keyboard = send.await_args.kwargs["reply_markup"]["inline_keyboard"]
                nonce = state["seedance_omni"]["reference_replacement_nonce"]
                self.assertIn(f"seedance_refs:replace:{nonce}", [button["callback_data"] for row in keyboard for button in row])
                self.assertTrue(self.s["_seedance25_matches_reference_replacement"](state, nonce))
                state["seedance_omni"]["video_file_ids"] = ["replacement"]
                await repeat(8, 9, state, "video_again:run:old-job")
                quote.assert_awaited_once_with(8, 9, state, "original prompt", confirmed=False)
                self.assertEqual(state["seedance_omni"]["video_file_ids"], ["original-video"])
                self.assertEqual(state["seedance_settings"]["provider_kind"], model)
                scope["get_reliable_job_state"].assert_awaited_with(
                    queue_name=TELEGRAM_VIDEO_REPEAT_STATE, job_id="old-job",
                )

    async def test_seedance26_telegram_displays_each_tariff_and_requotes_before_charge(self):
        notice = AsyncMock()
        charge = AsyncMock()
        scope = dict(
            globals(), _now=time.time, _seedance25_send_required=notice,
            _seedance25_charge_with_lease=charge, _busy_start=Mock(), _busy_is_active=Mock(return_value=False),
            _seedance_uses_kie_backend=Mock(return_value=True),
            _seedance_setting_int=lambda settings, key, default, **_: int(settings.get(key, default)),
            _seedance_prompt_limit_from_settings=Mock(return_value=2000),
        )
        exec(CONFIRMATION, scope)
        handler = scope["_seedance_start_generation_from_prompt"]
        price_table = Path(__file__).with_name("fixtures") / "seedance26_staging_tariffs.json"
        tariffs = {"720p": (25, 29), "1080p": (61, 65), "4k": (98, 103)}
        for quality, (old_tokens, new_tokens) in tariffs.items():
            with self.subTest(quality=quality):
                settings = {"provider_kind": "seedance25", "seedance_model": f"seedance26-{quality}", "duration": 5}
                state = {"mode": "seedance_t2v", "seedance_settings": settings}
                table = json.loads(price_table.read_text(encoding="utf-8"))
                with patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": json.dumps(table)}):
                    self.assertEqual(await handler(8, 9, state, "A paper boat"), {"ok": True})
                self.assertIn(f"Качество: {quality}", notice.await_args.args[1])
                self.assertIn(f"Стоимость: {old_tokens} токенов", notice.await_args.args[1])
                callback = notice.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
                self.assertTrue(scope["_seedance25_confirmation_matches_callback"](state, callback))
                self.assertEqual(state["seedance25_confirmation"]["cost_tokens"], old_tokens)

                table["toapis_cost_kopecks"][quality]["5,0"] += 2000
                with patch.dict(os.environ, {"SEEDANCE26_PRICE_TABLE": json.dumps(table)}):
                    self.assertEqual(await handler(8, 9, state, "A paper boat", confirmed=True), {"ok": True})
                self.assertEqual(state["seedance25_confirmation"]["cost_tokens"], new_tokens)
                self.assertIn(f"Стоимость: {new_tokens} токенов", notice.await_args.args[1])
        charge.assert_not_awaited()
        scope["_busy_start"].assert_not_called()

    async def test_wan_repeat_requotes_if_the_price_changes(self):
        notice = AsyncMock()
        price = Mock(return_value=14)
        scope = dict(
            globals(), _now=time.time, _seedance25_send_required=notice,
            _busy_start=Mock(), _busy_is_active=Mock(return_value=False),
            _seedance_uses_kie_backend=Mock(return_value=True), wan3_queue_conflicts=Mock(return_value=[]),
            WAN3_QUEUE_NAME="wan3-fixture", wan3_tokens_for_run=price, normalize_wan3_resolution=str,
            _seedance_setting_int=lambda settings, key, default, **_: int(settings.get(key, default)),
            _seedance_prompt_limit_from_settings=Mock(return_value=2000),
        )
        exec(CONFIRMATION, scope)
        handler = scope["_seedance_start_generation_from_prompt"]
        state = {"mode": "seedance_t2v", "seedance_settings": {
            "provider_kind": "wan3", "telegram_repeat_draft": True, "duration": 5,
        }}
        await handler(8, 9, state, "A paper boat")
        callback = notice.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertIn("Стоимость: 14 токенов", notice.await_args.args[1])
        self.assertTrue(scope["_seedance25_confirmation_matches_callback"](state, callback))
        price.return_value = 16
        await handler(8, 9, state, "A paper boat", confirmed=True)
        self.assertIn("Стоимость: 16 токенов", notice.await_args.args[1])
        self.assertFalse(scope["_seedance25_confirmation_matches_callback"](state, callback))
        scope["_busy_start"].assert_not_called()

    async def test_idle_message_reaches_normal_handler_without_a_draft_lease(self):
        self.client.eval.return_value = -1
        for fields, navigation in [({"text": "/start abc"}, 1), ({"text": "💰 Баланс"}, 1),
                                   ({"text": "hello"}, 0), ({"photo": [{"file_id": "f"}]}, 0),
                                   ({"web_app_data": {"data": '{"provider":"wan3"}'}}, 0)]:
            with self.subTest(fields=fields):
                update = message(**fields)
                self.assertEqual(await self.run_update(update), {"ok": True})
                self.dispatch.assert_awaited_with(update)
                self.assertEqual(self.client.eval.await_args.args[-2:], (0, navigation))
        self.s["load_seedance25_draft"].assert_not_awaited()
        self.s["_seedance25_save_shared_draft"].assert_not_awaited()
        self.s["_seedance25_clear_shared_draft"].assert_not_awaited()
        self.notice.assert_not_awaited()
        self.release.assert_not_awaited()

    async def test_seedance_webapp_reserves_lease_before_creating_first_snapshot(self):
        self.client.eval.return_value = 1
        for payload in ({"provider": "seedance_25"}, {"type": "seedance_settings", "variant": "2.5"},
                        {"preset": "seedance25-480p"}, {"model": "seedance26-720p"},
                        {"model": "seedance26-1080p"}, {"model": "seedance26-4k"}):
            self.s["STATE"].clear()
            def open_draft(_update):
                self.s["_seedance25_apply_shared_draft"](self.s["STATE"][8, 9], snapshot())
            self.dispatch.side_effect = open_draft
            await self.run_update(message(web_app_data={"data": json.dumps(payload)}))
            args = self.client.eval.await_args.args
            self.assertEqual(args[2:4], ("draft:8:9", "lock:seedance25_tg_draft:9"))
            self.assertEqual(args[-2:], (1, 0))
            self.s["_seedance25_save_shared_draft"].assert_awaited_with(8, 9, self.s["STATE"][8, 9])
            self.release.assert_awaited_with(9, args[4])

    async def test_prompt_waits_for_creator_then_recovers_saved_context_on_fresh_worker(self):
        self.s["SEEDANCE25_DRAFT_LOCK_WAIT_SECONDS"] = 1
        self.client.eval.side_effect = [0, 1]
        self.s["load_seedance25_draft"].return_value = snapshot()
        def append_prompt(_update):
            draft = self.s["STATE"][8, 9]["seedance_omni"]
            self.assertEqual(draft["image_file_ids"], ["frame"])
            draft["prompt"] += " plus this"
        self.dispatch.side_effect = append_prompt
        await self.run_update(message(text="plus this"))
        self.assertEqual(self.s["STATE"][8, 9]["seedance_omni"]["prompt"], "keep my prompt plus this")
        self.s["_seedance25_save_shared_draft"].assert_awaited_once()
        self.release.assert_awaited_once()
        self.notice.assert_not_awaited()

    async def test_reset_clears_draft_without_restoring_it(self):
        self.client.eval.return_value = 1
        await self.run_update(message(text="/reset"))
        self.assertEqual(self.client.eval.await_args.args[-2], 1)
        self.s["load_seedance25_draft"].assert_not_awaited()
        self.s["_seedance25_clear_shared_draft"].assert_awaited_once_with(8, 9)

    async def test_balance_preserves_saved_draft_and_start_leaves_it(self):
        self.client.eval.return_value = 1
        self.s["load_seedance25_draft"].return_value = snapshot()
        await self.run_update(message(text="💰 Баланс"))
        self.s["_seedance25_save_shared_draft"].assert_awaited_once()
        self.s["_seedance25_clear_shared_draft"].assert_not_awaited()
        self.dispatch.side_effect = lambda _: self.s["STATE"][8, 9].update(mode="chat")
        await self.run_update(message(text="/start"))
        self.s["_seedance25_clear_shared_draft"].assert_awaited_once_with(8, 9)

    async def test_shared_wan_callback_without_seedance_draft_reaches_handler(self):
        self.client.eval.return_value = -1
        update = {"callback_query": {"from": {"id": 9}, "message": {"chat": {"id": 8}},
                                     "data": "seedance_refs:done"}}
        await self.run_update(update)
        self.dispatch.assert_awaited_once_with(update)
        self.s["load_seedance25_draft"].assert_not_awaited()
        self.release.assert_not_awaited()

    async def test_old_replace_button_cannot_change_new_shared_draft(self):
        self.client.eval.return_value = 1
        stale = "a" * 32
        fresh = "b" * 32
        self.s["STATE"][8, 9] = {
            "mode": "seedance_omni", "ts": time.time(), "seedance_settings": {"provider_kind": "seedance25"},
            "seedance_omni": {"reference_replacement_nonce": stale, "video_file_ids": ["old-ref"]},
        }
        current = snapshot()
        current["context"].update(
            reference_replacement_nonce=fresh, video_file_ids=["new-ref"], video_durations_sec=[5],
        )
        current["seedance25_confirmation"] = {"nonce": "new-confirmation"}
        self.s["load_seedance25_draft"].return_value = current
        redis_url = os.getenv("NABEX_TEST_REDIS_URL")
        if redis_url:
            import queue_redis
            from redis.asyncio import Redis

            client = Redis.from_url(redis_url)
            self.addAsyncCleanup(client.aclose)
            self.enterContext(patch.object(queue_redis, "get_redis", new=AsyncMock(return_value=client)))
            self.enterContext(patch.object(queue_redis, "_SEEDANCE25_DRAFT_PREFIX", f"test:{uuid4().hex}"))
            await queue_redis.save_seedance25_draft(8, 9, current)
            self.addAsyncCleanup(queue_redis.clear_seedance25_draft, 8, 9)
            shared_before = await queue_redis.load_seedance25_draft(8, 9)
            self.s["load_seedance25_draft"].side_effect = queue_redis.load_seedance25_draft

        def update(data):
            return {"callback_query": {"data": data, "from": {"id": 9}, "message": {"chat": {"id": 8}}}}

        for data in ("seedance_refs:replace", f"seedance_refs:replace:{stale}"):
            await self.run_update(update(data))
            self.assertEqual(self.s["STATE"][8, 9]["seedance_omni"], current["context"])
            self.assertEqual(self.s["STATE"][8, 9]["seedance25_confirmation"], current["seedance25_confirmation"])
        self.dispatch.assert_not_awaited()
        self.s["_seedance25_save_shared_draft"].assert_not_awaited()
        self.s["load_seedance25_draft"].assert_awaited_with(8, 9)
        if redis_url:
            self.assertEqual(await queue_redis.load_seedance25_draft(8, 9), shared_before)

        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        branch = next(
            node for node in ast.walk(tree) if isinstance(node, ast.If)
            and ast.unparse(node.test) == "chat_id and user_id and data.startswith('seedance_refs:')"
        )
        wrapper = ast.parse("async def dispatch_references(chat_id, user_id, data):\n    pass")
        wrapper.body[0].body = [branch]
        self.s.update(
            _seedance_send_for_provider=AsyncMock(),
            _seedance_collect_summary_text=Mock(return_value=""),
            _seedance_refs_collect_kb=Mock(return_value={}),
        )
        exec(compile(ast.fix_missing_locations(wrapper), "main.py", "exec"), self.s)

        async def dispatch(event):
            return await self.s["dispatch_references"](8, 9, event["callback_query"]["data"])

        self.dispatch.side_effect = dispatch
        await self.run_update(update(f"seedance_refs:replace:{fresh}"))
        draft = self.s["STATE"][8, 9]
        self.assertEqual(draft["seedance_omni"]["step"], "collect_refs")
        self.assertEqual(draft["seedance_omni"]["prompt"], current["context"]["prompt"])
        self.assertNotIn("video_file_ids", draft["seedance_omni"])
        self.assertNotIn("seedance25_confirmation", draft)
        self.s["_seedance25_save_shared_draft"].assert_awaited_once()

    async def test_busy_retries_only_report_on_last_attempt_without_touching_other_lease(self):
        self.client.eval.return_value = 0
        for attempt in range(1, 4):
            with self.assertRaises(self.s["_TelegramDraftRoutingError"]):
                await self.s["_handle_job"]({"update": message(text="Баланс"), "_attempt": attempt})
            self.assertEqual(self.notice.await_count, int(attempt == 3))
        self.assertNotIn("Seedance", self.notice.await_args.args[1])
        self.assertFalse(self.notice.await_args.kwargs["sync_active_draft"])
        self.dispatch.assert_not_awaited()
        self.s["_seedance25_save_shared_draft"].assert_not_awaited()
        self.release.assert_not_awaited()

    async def test_redis_error_does_not_dispatch_ambiguous_prompt_or_name_a_model(self):
        self.client.eval.side_effect = TimeoutError()
        with self.assertRaises(self.s["_TelegramDraftRoutingError"]):
            await self.run_update(message(text="my prompt"))
        self.dispatch.assert_not_awaited()
        self.assertNotIn("Seedance", self.notice.await_args.args[1])
        self.release.assert_not_awaited()

    async def test_invalid_existing_snapshot_is_not_dispatched(self):
        self.client.eval.return_value = 1
        self.s["load_seedance25_draft"].return_value = {"mode": "broken"}
        with self.assertRaises(self.s["_Seedance25DraftRestoreError"]):
            await self.run_update(message(text="my prompt"))
        self.dispatch.assert_not_awaited()
        self.assertIn("Seedance", self.notice.await_args.args[1])
        self.assertFalse(self.notice.await_args.kwargs["sync_active_draft"])
        self.release.assert_awaited_once()
