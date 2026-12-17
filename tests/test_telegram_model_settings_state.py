"""Model settings validation and isolated Redis revision tests."""
import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from redis.asyncio import Redis

import telegram_model_settings_state as state


class SettingsValidationTests(unittest.TestCase):
    def test_only_allowlisted_settings_survive(self):
        value = state.snapshot_settings({
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9", "prompt": "private", "refs": [b"private"]},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
            "balance": 20, "seedance_settings": {"prompt": "private"},
            "mode": "nano_banana_3_i2i",
        })
        self.assertEqual(value, {
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9"},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
        })

    def test_invalid_values_rejected(self):
        for settings in (
            {"resolution": "unknown"},
            {"resolution": b"4K"},
            {"aspect_ratio": ["auto"]},
            {"background": "transparent", "output_format": "jpeg"},
        ):
            with self.assertRaises(state.InvalidSettings):
                state.snapshot_settings({"nano_banana_3_settings": settings})

    def test_private_chat_identity_required(self):
        for chat, user in ((-100, 1), (2, 1), (True, 1), (0, 0), ("1", 1)):
            with self.assertRaises(state.InvalidSettings):
                state.settings_key(chat, user)

    def test_unsupported_version_and_unexpected_fields_rejected(self):
        for raw in ('{"version":2,"revision":"00000000000000000000000000000000","settings":{}}',
                    '{"version":1,"revision":"00000000000000000000000000000000","settings":{"private":"x"}}',
                    '{"version":true,"revision":"00000000000000000000000000000000","settings":{}}',
                    "invalid json", " " * 2049):
            with self.assertRaises(state.InvalidSettings):
                state._decode(raw)


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "disposable Redis required")
class SettingsRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["NABEX_TEST_REDIS_URL"]
        parsed = urlsplit(url)
        if parsed.scheme != "redis" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/15":
            self.fail("Tests require disposable loopback Redis database 15")
        self.redis = Redis.from_url(url, decode_responses=True)
        self.user = int(uuid4().hex[:12], 16) + 1
        self.other = self.user + 1
        self.key = state.settings_key(self.user, self.user)
        self.other_key = state.settings_key(self.other, self.other)
        patcher = patch.object(state, "get_redis", new=AsyncMock(return_value=self.redis))
        patcher.start()
        self.addCleanup(patcher.stop)

        async def cleanup():
            try:
                await self.redis.delete(self.key, self.other_key)
            finally:
                await self.redis.aclose()

        self.addAsyncCleanup(cleanup)
        self.assertTrue(await self.redis.ping())

    async def save(self, resolution, revision):
        return await state.save_settings(self.user, self.user, {
            "nano_banana_3_settings": {"resolution": resolution},
        }, expected_revision=revision)

    async def test_roundtrip_ttl_and_separate_users(self):
        self.assertIsNone(await state.load_settings(self.user, self.user))
        record = await self.save("4K", None)
        self.assertEqual(await state.load_settings(self.user, self.user), record)
        self.assertIsNone(await state.load_settings(self.other, self.other))
        self.assertGreater(await self.redis.ttl(self.key), 0)
        self.assertLessEqual(await self.redis.ttl(self.key), state.TTL_SECONDS)

    async def test_fresh_client_restores_both_models(self):
        # A new Redis connection simulates loss of process-local client state.
        settings = {
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9"},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
        }
        original = await state.save_settings(
            self.user, self.user, settings, expected_revision=None,
        )
        fresh = Redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        try:
            with patch.object(state, "get_redis", new=AsyncMock(return_value=fresh)):
                restored = await state.load_settings(self.user, self.user)
                self.assertEqual(restored, original)
                self.assertEqual(restored["settings"], settings)
                self.assertIsNone(await state.load_settings(self.other, self.other))
                updated = {
                    **restored["settings"],
                    "gpt_image_26_settings": {"quality": "high", "output_format": "jpeg"},
                }
                saved = await state.save_settings(
                    self.user, self.user, updated, expected_revision=restored["revision"],
                )
                self.assertEqual(saved["settings"]["nano_banana_3_settings"],
                                 settings["nano_banana_3_settings"])
                self.assertEqual(await state.load_settings(self.user, self.user), saved)
        finally:
            await fresh.aclose()
        self.assertEqual(await state.load_settings(self.user, self.user), saved)

    async def test_reset_restores_empty_record_on_new_connection(self):
        original = await self.save("4K", None)
        reset = await state.reset_settings(
            self.user, self.user, expected_revision=original["revision"],
        )
        fresh = Redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        try:
            with patch.object(state, "get_redis", new=AsyncMock(return_value=fresh)):
                self.assertEqual(await state.load_settings(self.user, self.user), reset)
                self.assertEqual(reset["settings"], {})
                with self.assertRaises(state.SettingsConflict):
                    await self.save("8K", original["revision"])
        finally:
            await fresh.aclose()

    async def test_concurrent_writers_only_one_wins(self):
        initial = await self.save("1K", None)
        result = await asyncio.gather(
            self.save("2K", initial["revision"]),
            self.save("4K", initial["revision"]),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(x, state.SettingsConflict) for x in result), 1)
        winner = next(x for x in result if isinstance(x, dict))
        self.assertEqual(await state.load_settings(self.user, self.user), winner)

    async def test_reset_prevents_stale_writer(self):
        initial = await self.save("1K", None)
        reset = await state.reset_settings(self.user, self.user, expected_revision=initial["revision"])
        self.assertEqual(reset["settings"], {})
        with self.assertRaises(state.SettingsConflict):
            await self.save("8K", initial["revision"])
        self.assertEqual(await state.load_settings(self.user, self.user), reset)

    async def test_expired_record_cannot_be_resurrected_by_old_revision(self):
        initial = await self.save("1K", None)
        await self.redis.delete(self.key)
        with self.assertRaises(state.SettingsConflict):
            await self.save("4K", initial["revision"])
        self.assertIsNone(await state.load_settings(self.user, self.user))

    async def test_corrupt_storage_is_not_treated_as_empty(self):
        await self.redis.set(self.key, "invalid")
        with self.assertRaises(state.InvalidSettings):
            await state.load_settings(self.user, self.user)
        with self.assertRaises(state.InvalidSettings):
            await self.save("1K", None)
        self.assertEqual(await self.redis.get(self.key), "invalid")

    async def test_handler_navigation_restores_two_models_after_memory_loss(self):
        import main as bot
        from contextlib import ExitStack

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}))
            stack.enter_context(patch.object(bot, "STATE", {}))
            stack.enter_context(patch.object(bot, "PROCESSED_MESSAGES", {}))
            stack.enter_context(patch.object(bot, "_schedule_track_user_activity"))
            stack.enter_context(patch.object(bot, "_nano_banana_3_telegram_status", return_value={"available": True, "generation_enabled": False}))
            stack.enter_context(patch.object(bot, "tg_send_message", new_callable=AsyncMock))
            stack.enter_context(patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock))
            charge = stack.enter_context(patch.object(bot, "add_tokens"))
            nbcharge = stack.enter_context(patch.object(bot, "charge_nb3_once"))
            enqueue = stack.enter_context(patch.object(bot, "enqueue_image26_job", new_callable=AsyncMock))
            nbqueue = stack.enter_context(patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock))
            seq = 0

            async def message(label):
                nonlocal seq
                seq += 1
                return await bot._process_telegram_update_impl({"message": {
                    "message_id": seq, "from": {"id": self.user},
                    "chat": {"id": self.user, "type": "private"}, "text": label,
                }})

            async def callback(data):
                nonlocal seq
                seq += 1
                return await bot._process_telegram_update_impl({"callback_query": {
                    "id": str(seq), "from": {"id": self.user},
                    "message": {"chat": {"id": self.user, "type": "private"}},
                    "data": data,
                }})

            await message("Nano Banana 3")
            await callback("nb3:res:4K")
            await message("GPT Image 2.6 Flare")
            await callback("gi26:quality:high")
            await callback("gi26:format:webp")
            saved = await state.load_settings(self.user, self.user)
            self.assertEqual(saved["settings"]["nano_banana_3_settings"]["resolution"], "4K")
            self.assertEqual(saved["settings"]["gpt_image_26_settings"]["quality"], "high")

            bot.STATE.clear()
            await message("Nano Banana 3")
            await message("Картинка→Картинка")
            st = bot._ensure_state(self.user, self.user)
            self.assertEqual(st["nano_banana_3_i2i"]["resolution"], "4K")
            await callback("nb3:aspect:match_input_image")
            bot.STATE.clear()
            await message("Nano Banana 3")
            await message("Текст→Картинка")
            st = bot._ensure_state(self.user, self.user)
            self.assertEqual(st["nano_banana_3_t2i"]["aspect_ratio"], "auto")

            bot.STATE.clear()
            await message("GPT Image 2.6 Sunburst")
            await message("Текст→Картинка")
            st = bot._ensure_state(self.user, self.user)
            self.assertEqual(st["gpt_image_26_t2i"]["quality"], "high")
            self.assertEqual(st["gpt_image_26_t2i"]["output_format"], "webp")
            self.assertEqual(st["gpt_image_26_t2i"]["model"], "gpt-image-2.6-sunburst")
            self.assertIsNone(await state.load_settings(self.other, self.other))
            charge.assert_not_called()
            nbcharge.assert_not_called()
            enqueue.assert_not_awaited()
            nbqueue.assert_not_awaited()

    async def test_handler_failed_save_never_confirms_or_changes_local_settings(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(state, "save_settings", new=AsyncMock(side_effect=state.SettingsConflict("changed"))),
        ):
            st = bot._ensure_state(self.user, self.user)
            st["nano_banana_3_settings"] = {"resolution": "1K"}
            await bot._process_telegram_update_impl({"callback_query": {
                "id": "test", "from": {"id": self.user},
                "message": {"chat": {"id": self.user, "type": "private"}},
                "data": "nb3:res:8K",
            }})
            self.assertEqual(st["nano_banana_3_settings"], {"resolution": "1K"})
            self.assertIsNone(await state.load_settings(self.user, self.user))
            send.assert_awaited_once()
            self.assertIn("не подтверждено", send.await_args.args[1])

    async def test_handler_disabled_gate_skips_redis(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "0"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(state, "load_settings", new=AsyncMock(side_effect=AssertionError("unexpected Redis read"))) as read,
            patch.object(state, "save_settings", new=AsyncMock(side_effect=AssertionError("unexpected Redis write"))) as save,
        ):
            await bot._process_telegram_update_impl({"callback_query": {
                "id": "test", "from": {"id": self.user},
                "message": {"chat": {"id": self.user, "type": "private"}},
                "data": "nb3:res:4K",
            }})
            self.assertEqual(bot._ensure_state(self.user, self.user)["nano_banana_3_settings"]["resolution"], "4K")
            read.assert_not_awaited()
            save.assert_not_awaited()

    async def test_model_reset_preserves_other_model_and_active_references(self):
        import main as bot
        initial = await state.save_settings(self.user, self.user, {
            "nano_banana_3_settings": {"resolution": "8K", "aspect_ratio": "16:9"},
            "gpt_image_26_settings": {"quality": "high", "output_format": "webp"},
        }, expected_revision=None)
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "charge_nb3_once") as nbcharge,
            patch.object(bot, "enqueue_image26_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock) as nbqueue,
        ):
            st = bot._ensure_state(self.user, self.user)
            st["mode"] = "nano_banana_3_i2i"
            st["nano_banana_3_i2i"] = {
                "step": "need_prompt", "photo_file_ids": ["test-file"],
                "resolution": "8K", "aspect_ratio": "16:9",
            }

            async def reset(data):
                await bot._process_telegram_update_impl({"callback_query": {
                    "id": data, "from": {"id": self.user},
                    "message": {"chat": {"id": self.user, "type": "private"}},
                    "data": data,
                }})

            await reset("nb3:reset")
            current = await state.load_settings(self.user, self.user)
            self.assertNotEqual(initial["revision"], current["revision"])
            self.assertNotIn("nano_banana_3_settings", current["settings"])
            self.assertEqual(current["settings"]["gpt_image_26_settings"],
                             initial["settings"]["gpt_image_26_settings"])
            self.assertEqual(st["nano_banana_3_i2i"]["resolution"], "1K")
            self.assertEqual(st["nano_banana_3_i2i"]["photo_file_ids"], ["test-file"])
            self.assertEqual(st["nano_banana_3_i2i"]["step"], "need_prompt")
            self.assertIn("Настройки сброшены", send.await_args.args[1])
            with self.assertRaises(state.SettingsConflict):
                await self.save("8K", initial["revision"])

            await reset("gi26:reset")
            self.assertEqual((await state.load_settings(self.user, self.user))["settings"], {})
            self.assertEqual(st["gpt_image_26_settings"]["quality"], "medium")
            self.assertEqual(st["nano_banana_3_i2i"]["photo_file_ids"], ["test-file"])
            self.assertIsNone(await state.load_settings(self.other, self.other))
            charge.assert_not_called()
            nbcharge.assert_not_called()
            enqueue.assert_not_awaited()
            nbqueue.assert_not_awaited()

    async def test_reset_button_is_gated_and_group_reset_never_uses_redis(self):
        import main as bot
        for keyboard, callback in (
            (bot._nano_banana_3_settings_inline_kb, "nb3:reset"),
            (bot._gpt_image_26_settings_inline_kb, "gi26:reset"),
        ):
            self.assertNotIn(callback, [b["callback_data"] for row in keyboard()["inline_keyboard"] for b in row])
            self.assertIn(callback, [b["callback_data"] for row in keyboard(persistent=True)["inline_keyboard"] for b in row])
        for enabled, chat_id, chat_type in (("0", self.user, "private"), ("1", -100, "group")):
            with (
                patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": enabled}),
                patch.object(bot, "STATE", {}),
                patch.object(bot, "_schedule_track_user_activity"),
                patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
                patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
                patch.object(state, "load_settings", new=AsyncMock()) as read,
                patch.object(state, "save_settings", new=AsyncMock()) as save,
            ):
                await bot._process_telegram_update_impl({"callback_query": {
                    "id": "test", "from": {"id": self.user},
                    "message": {"chat": {"id": chat_id, "type": chat_type}},
                    "data": "nb3:reset",
                }})
                read.assert_not_awaited()
                save.assert_not_awaited()
                send.assert_not_awaited()

    async def test_seedream_preferences_restore_and_reset_without_other_model_changes(self):
        import main as bot
        initial = await state.save_settings(self.user, self.user, {
            "nano_banana_3_settings": {"resolution": "4K"},
        }, expected_revision=None)
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_seedream_5_pro_user_cost", return_value=1),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
        ):
            seq = 0

            async def message(label):
                nonlocal seq
                seq += 1
                await bot._process_telegram_update_impl({"message": {
                    "message_id": seq, "from": {"id": self.user},
                    "chat": {"id": self.user, "type": "private"}, "text": label,
                }})

            async def callback(data):
                await bot._process_telegram_update_impl({"callback_query": {
                    "id": data, "from": {"id": self.user},
                    "message": {"chat": {"id": self.user, "type": "private"}},
                    "data": data,
                }})

            await message("Seedream 5.0 Pro")
            await message("Текст→Картинка")
            await callback("sd5p:t2i:res:1K")
            await callback("sd5p:t2i:aspect:3:2")
            saved = await state.load_settings(self.user, self.user)
            self.assertEqual(saved["settings"]["seedream_5_pro_settings"], {"resolution": "1K", "aspect_ratio": "3:2"})
            self.assertEqual(saved["settings"]["nano_banana_3_settings"], initial["settings"]["nano_banana_3_settings"])
            await callback("sd5p:t2i:res:8K")
            self.assertEqual(await state.load_settings(self.user, self.user), saved)

            bot.STATE.clear()
            await message("Seedream 5.0 Pro")
            await message("Картинка→Картинка")
            st = bot._ensure_state(self.user, self.user)
            self.assertEqual(st["seedream_5_pro_i2i"]["resolution"], "1K")
            self.assertEqual(st["seedream_5_pro_i2i"]["aspect_ratio"], "3:2")
            st["seedream_5_pro_i2i"]["photo_file_ids"] = ["test-file"]
            await callback("sd5p:i2i:reset")
            current = await state.load_settings(self.user, self.user)
            self.assertNotIn("seedream_5_pro_settings", current["settings"])
            self.assertEqual(current["settings"]["nano_banana_3_settings"], initial["settings"]["nano_banana_3_settings"])
            self.assertEqual(st["seedream_5_pro_i2i"]["resolution"], "2K")
            self.assertEqual(st["seedream_5_pro_i2i"]["photo_file_ids"], ["test-file"])
            self.assertIsNone(await state.load_settings(self.other, self.other))
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_seedream_failed_save_does_not_change_active_draft(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(state, "save_settings", new=AsyncMock(side_effect=state.SettingsConflict("changed"))),
        ):
            st = bot._ensure_state(self.user, self.user)
            st["mode"] = "seedream_5_pro_i2i"
            st["seedream_5_pro_i2i"] = {"resolution": "2K", "photo_file_ids": ["test-file"]}
            before = dict(st["seedream_5_pro_i2i"])
            await bot._process_telegram_update_impl({"callback_query": {
                "id": "test", "from": {"id": self.user},
                "message": {"chat": {"id": self.user, "type": "private"}},
                "data": "sd5p:i2i:res:1K",
            }})
            self.assertEqual(st["seedream_5_pro_i2i"], before)
            self.assertIsNone(await state.load_settings(self.user, self.user))
            self.assertIn("не подтверждено", send.await_args.args[1])

    async def test_gpt_image_2_preferences_restore_legacy_and_reset(self):
        import main as bot
        initial = await state.save_settings(self.user, self.user, {
            "nano_banana_3_settings": {"resolution": "4K"},
        }, expected_revision=None)
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_gpt_image_2_kie_user_cost", return_value=1),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
        ):
            seq = 0

            async def message(label):
                nonlocal seq
                seq += 1
                await bot._process_telegram_update_impl({"message": {
                    "message_id": seq, "from": {"id": self.user},
                    "chat": {"id": self.user, "type": "private"}, "text": label,
                }})

            async def callback(data):
                await bot._process_telegram_update_impl({"callback_query": {
                    "id": data, "from": {"id": self.user},
                    "message": {"chat": {"id": self.user, "type": "private"}},
                    "data": data,
                }})

            await message("GPT Image 2.0")
            await message("Текст→Картинка")
            await callback("gi2k:t2i:res:4K")
            await callback("gi2k:t2i:aspect:21:9")
            saved = await state.load_settings(self.user, self.user)
            self.assertEqual(saved["settings"]["gpt_image_2_kie_settings"], {"resolution": "4K", "aspect_ratio": "21:9"})
            await callback("gi2k:t2i:res:8K")
            self.assertEqual(await state.load_settings(self.user, self.user), saved)

            bot.STATE.clear()
            await message("GPT Image 2.0")
            await message("Картинка→Картинка")
            st = bot._ensure_state(self.user, self.user)
            self.assertEqual(st["gpt_image_2_kie_i2i"]["resolution"], "4K")
            self.assertEqual(st["gpt_image_2_kie_i2i"]["aspect_ratio"], "21:9")
            st["gpt_image_2_kie_i2i"]["photo_file_ids"] = ["test-file"]
            await callback("gi2k:i2i:reset")
            current = await state.load_settings(self.user, self.user)
            self.assertNotIn("gpt_image_2_kie_settings", current["settings"])
            self.assertEqual(current["settings"]["nano_banana_3_settings"], initial["settings"]["nano_banana_3_settings"])
            self.assertEqual(st["gpt_image_2_kie_i2i"]["resolution"], "2K")
            self.assertEqual(st["gpt_image_2_kie_i2i"]["photo_file_ids"], ["test-file"])

            await callback("gi2:t2i:aspect:1:1")
            legacy = await state.load_settings(self.user, self.user)
            self.assertEqual(legacy["settings"]["gpt_image_2_kie_settings"], {"resolution": "2K", "aspect_ratio": bot._legacy_gpt_image_2_aspect_to_kie("1:1")})
            self.assertEqual(legacy["settings"]["nano_banana_3_settings"], initial["settings"]["nano_banana_3_settings"])
            self.assertIsNone(await state.load_settings(self.other, self.other))
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_gpt_image_2_failed_save_keeps_active_references(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_MODEL_SETTINGS_PERSISTENCE": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(state, "save_settings", new=AsyncMock(side_effect=state.SettingsConflict("changed"))),
        ):
            st = bot._ensure_state(self.user, self.user)
            st["mode"] = "gpt_image_2_kie_i2i"
            st["gpt_image_2_kie_i2i"] = {"resolution": "2K", "photo_file_ids": ["test-file"]}
            before = dict(st["gpt_image_2_kie_i2i"])
            await bot._process_telegram_update_impl({"callback_query": {
                "id": "test", "from": {"id": self.user},
                "message": {"chat": {"id": self.user, "type": "private"}},
                "data": "gi2k:i2i:res:4K",
            }})
            self.assertEqual(st["gpt_image_2_kie_i2i"], before)
            self.assertIsNone(await state.load_settings(self.user, self.user))
            self.assertIn("не подтверждено", send.await_args.args[1])

    async def test_video_keyboard_opaque_scope_stable_and_separate(self):
        import main as bot
        from urllib.parse import urlsplit, parse_qs

        with patch.object(bot, "TELEGRAM_BOT_TOKEN", "synthetic-test-secret"):
            url = "https://example.invalid/webapp/kling?x=1#existing"
            first = bot._video_preferences_url(url, 101)
            second = bot._video_preferences_url(url, 202)
            scope = parse_qs(urlsplit(first).query)["video_pref_scope"][0]
            self.assertRegex(scope, r"^[a-f0-9]{64}$")
            self.assertEqual(first, bot._video_preferences_url(url, 101))
            self.assertNotEqual(first, second)
            self.assertEqual(parse_qs(urlsplit(first).query)["x"], ["1"])
            self.assertEqual(urlsplit(first).fragment, "existing")
            self.assertNotIn("synthetic-test-secret", first)
            self.assertNotIn("uid=", first)
            self.assertEqual(bot._video_preferences_url(url, None), url)
            self.assertEqual(bot._video_preferences_url("http://example.invalid", 101), "http://example.invalid")
            with patch.object(bot, "WEBAPP_KLING_URL", url):
                menu = bot._main_menu_keyboard(user_id=101)
                self.assertEqual(menu["keyboard"][1][0]["web_app"]["url"], first)
        with patch.object(bot, "TELEGRAM_BOT_TOKEN", ""):
            self.assertEqual(bot._video_preferences_url(url, 101), url)

    async def test_redis_failure_propagates(self):
        with patch.object(state, "get_redis", new=AsyncMock(side_effect=RuntimeError("unavailable"))):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                await state.load_settings(self.user, self.user)


if __name__ == "__main__":
    unittest.main()
