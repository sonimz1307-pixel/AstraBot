"""Repeat callbacks against isolated Redis, with only local billing and queues."""
import asyncio
import os
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import redis.asyncio

import billing_db
import main as bot
import kling3_kie_telegram_handler as kling_new
import kling3_turbo_telegram_handler as kling_turbo
import kling45_telegram_handler as kling45
import queue_redis
import telegram_generation_repeat as repeat


class TelegramGenerationRepeatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.getenv("NABEX_TEST_REDIS_URL")
        if not url:
            self.skipTest("Disposable Redis is required")
        self.redis = redis.asyncio.from_url(url)
        self.addAsyncCleanup(self.redis.aclose)
        self.get_redis = AsyncMock(return_value=self.redis)
        self.enterContext(patch.object(repeat, "get_redis", self.get_redis))
        self.enterContext(patch.object(queue_redis, "get_redis", self.get_redis))
        self.enterContext(patch.object(repeat, "_PREFIX", f"repeat-ci:{uuid4().hex}"))
        self.user = 821
        self.send = self.enterContext(patch.object(bot, "tg_send_message", new_callable=AsyncMock))

    def callback(self, data, user=None):
        user = self.user if user is None else user
        return {"id": uuid4().hex, "data": data, "from": {"id": user},
                "message": {"chat": {"id": user, "type": "private"}}}

    async def button_pair(self, route, params):
        job = {**params, "chat_id": self.user, "user_id": self.user, "job_id": uuid4().hex}
        buttons = await repeat.result_keyboard(job, route, params)
        return [button["callback_data"] for button in buttons["inline_keyboard"][-1]]

    async def press(self, data, user=None):
        self.assertTrue(await repeat.handle_callback(self.callback(data, user), self.send, bot._launch_tg_generation_repeat))

    def quote(self):
        return self.send.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]

    async def test_seedance_repeat_buttons_preserve_the_voiceover_button(self):
        from worker_gen import _seedance_kie_repeat_keyboard

        existing = {"inline_keyboard": [[{"text": "Озвучить видео", "url": "https://editor.test/video"}]]}
        job = {"job_id": uuid4().hex, "chat_id": self.user, "user_id": self.user,
               "provider_kind": "seedance_kie", "seedance_model": "seedance-kie-480p", "prompt": "A bird"}

        keyboard = await _seedance_kie_repeat_keyboard(job, keyboard=existing)

        self.assertEqual(keyboard["inline_keyboard"][0], existing["inline_keyboard"][0])
        repeat_buttons = keyboard["inline_keyboard"][1]
        self.assertEqual(len(repeat_buttons), 2)
        self.assertTrue(repeat_buttons[0]["callback_data"].startswith("genagain:open:"))
        self.assertTrue(repeat_buttons[1]["callback_data"].startswith("genagain:edit:"))

    async def test_kling_turbo_shows_price_and_accepts_one_concurrent_confirmation(self):
        first, _ = await self.button_pair("kling3_turbo", {
            "mode": "text_to_video", "prompt": "Clouds drifting", "resolution": "720p", "duration": 5,
        })
        with (
            patch.object(kling_turbo, "get_balance", return_value=300),
            patch.object(kling_turbo, "add_tokens") as debit,
            patch.object(kling_turbo, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(first)
            self.assertIn("Стоимость:", self.send.await_args.args[1])
            debit.assert_not_called()
            enqueue.assert_not_awaited()
            confirm = self.quote()
            await asyncio.gather(self.press(confirm), self.press(confirm))
            debit.assert_called_once()
            enqueue.assert_awaited_once()
            self.assertEqual(enqueue.await_args.args[0]["charge_tokens"], -debit.call_args.args[1])

    async def test_kling_new_and_kling45_keep_their_existing_billing_paths(self):
        job = {"prompt": "Clouds drifting", "mode": "text_to_video", "kie_mode": "pro",
               "resolution": "720p", "duration": 5, "aspect_ratio": "16:9"}
        for route in ("kling3_kie", "kling45"):
            with self.subTest(route=route), ExitStack() as stack:
                first, _ = await self.button_pair(route, {**job, "resolution": "480p"} if route == "kling45" else job)
                stack.enter_context(patch.object(bot, "get_balance", return_value=300))
                if route == "kling45":
                    stack.enter_context(patch.object(billing_db, "get_balance", return_value=300))
                    stack.enter_context(patch.multiple(
                        kling45, kling45_telegram_enabled=Mock(return_value=True),
                        kling45_generation_allowed=Mock(return_value=True),
                        kling45_public_enabled=Mock(return_value=True), validate_public_generation=Mock(),
                        ensure_user_row=Mock(), get_redis=self.get_redis,
                    ))
                    debit = stack.enter_context(patch.object(kling45, "charge_kling45_once"))
                    enqueue = stack.enter_context(patch.object(kling45, "enqueue_reliable_job", new_callable=AsyncMock))
                else:
                    stack.enter_context(patch.multiple(kling_new, ensure_user_row=Mock(), get_balance=Mock(return_value=300)))
                    debit = stack.enter_context(patch.object(kling_new, "add_tokens"))
                    enqueue = stack.enter_context(patch.object(kling_new, "enqueue_telegram_repeat_once", new_callable=AsyncMock))
                await self.press(first)
                self.assertIn("Стоимость:", self.send.await_args.args[1])
                debit.assert_not_called()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                debit.assert_called_once()
                enqueue.assert_awaited_once()
                self.assertEqual(abs(debit.call_args.args[1]), enqueue.await_args.args[0]["charge_tokens"])

    async def test_veo_rechecks_tariff_and_same_old_button_yields_same_new_quote(self):
        first, _ = await self.button_pair("veo_relax", {
            "mode": "text_to_video", "prompt": "Clouds drifting", "resolution": "1080p", "duration": 8,
        })
        with (
            patch.object(bot, "_veo31_fast_relax_is_included_for_user", return_value=False),
            patch.object(bot, "_veo31_fast_relax_delay_sec_for_user", return_value=31),
            patch.object(bot, "veo31_fast_relax_tokens_for_run", return_value=5) as price,
            patch.object(bot, "get_balance", return_value=300),
            patch.object(bot, "add_tokens") as debit,
            patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(first)
            self.assertIn("Стоимость: 5 ток.", self.send.await_args.args[1])
            old = self.quote()
            price.return_value = 7
            await self.press(old)
            self.assertIn("Стоимость: 7 ток.", self.send.await_args.args[1])
            new = self.quote()
            await self.press(old)
            self.assertEqual(self.quote(), new)
            debit.assert_not_called()
            enqueue.assert_not_awaited()
            await asyncio.gather(self.press(new), self.press(new))
            price.return_value = 5
            await self.press(old)
            debit.assert_called_once()
            self.assertEqual(debit.call_args.args, (self.user, -7))
            enqueue.assert_awaited_once()
            self.assertEqual(enqueue.await_args.kwargs["delay_sec"], 31)

    async def test_image_edit_replaces_photo_without_carrying_a_paid_confirmation(self):
        _, edit = await self.button_pair("gpt_image_26", {
            "model": "gpt-image-2.6-flare", "prompt": "Original", "mode": "image_to_image",
            "aspect_ratio": "3:2", "photo_file_ids": ["previous"],
        })
        with (
            patch.object(bot, "_gpt_image_26_telegram_enabled", return_value=True),
            patch.object(bot, "_gpt_image_26_telegram_cost", return_value=2),
            patch.object(bot, "ensure_user_row"),
            patch.object(bot, "get_balance", return_value=300),
            patch.object(bot, "ledger_ref_exists", return_value=False),
            patch.object(bot, "add_tokens") as debit,
            patch.object(bot, "enqueue_image26_job", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(edit, user=999)
            self.assertNotIn("reply_markup", self.send.await_args.kwargs)
            await self.press(edit)
            message = {
                **self.callback(edit)["message"],
                "from": {"id": self.user}, "message_id": 442,
                "reply_to_message": {"text": self.send.await_args.args[1], "from": {"is_bot": True}},
                "caption": "Edited prompt", "photo": [{"file_id": "replacement"}],
            }
            self.assertTrue(await repeat.handle_message(message, self.send, bot._launch_tg_generation_repeat))
            self.assertIn("Стоимость: 2 ток.", self.send.await_args.args[1])
            debit.assert_not_called()
            confirm = self.quote()
            await self.press(confirm, user=999)
            debit.assert_not_called()
            await asyncio.gather(self.press(confirm), self.press(confirm))
            debit.assert_called_once()
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual((job["prompt"], job["photo_file_ids"], job["aspect_ratio"]),
                             ("Edited prompt", ["replacement"], "3:2"))

    async def test_veo_fast_and_pro_keep_prompt_frames_and_quoted_price(self):
        for variant, cost in (("fast", 16), ("pro", 24)):
            with self.subTest(variant=variant), ExitStack() as stack:
                first, _ = await self.button_pair("veo", {
                    "prompt": "A scene", "mode": "image_to_video", "veo_model": variant, "duration": 8,
                    "resolution": "1080p", "aspect_ratio": "16:9", "generate_audio": True,
                    "start_file_id": "first", "last_file_id": "last", "reference_file_ids": ["reference"],
                })
                stack.enter_context(patch.multiple(bot, _busy_is_active=Mock(return_value=False),
                                                   _busy_start=Mock(), _busy_end=Mock(), get_balance=Mock(return_value=300)))
                download = stack.enter_context(patch.object(bot, "_download_repeat_photo", new=AsyncMock(side_effect=str.encode)))
                debit = stack.enter_context(patch.object(bot, "add_tokens"))
                synthesize = stack.enter_context(patch.object(bot, "run_veo_image_to_video", new=AsyncMock(return_value="https://example.test/video.mp4")))
                deliver = stack.enter_context(patch.object(bot, "tg_send_video_url", new_callable=AsyncMock))
                await self.press(first)
                self.assertIn(f"Стоимость: {cost} ток.", self.send.await_args.args[1])
                download.assert_not_awaited()
                debit.assert_not_called()
                confirmation = self.quote()
                await asyncio.gather(self.press(confirmation), self.press(confirmation))
                debit.assert_called_once()
                self.assertEqual(debit.call_args.args, (self.user, -cost))
                synthesize.assert_awaited_once()
                self.assertEqual(synthesize.await_args.kwargs["last_frame_bytes"], b"last")
                self.assertEqual(synthesize.await_args.kwargs["reference_images_bytes"], [b"reference"])
                deliver.assert_awaited_once()
                self.assertEqual(len(deliver.await_args.kwargs["reply_markup"]["inline_keyboard"][0]), 2)

    async def test_audio_quotes_do_not_charge_or_consume_quota_before_confirmation(self):
        for route, params, expected in (
            ("tts", {"text": "A voice line", "voice_id": next(iter(bot.KIE_TTS_VOICE_IDS)), "voice_name": "Test"}, 0),
            ("suno", {"settings": {"ai": "suno", "music_mode": "prompt", "gpt_description_prompt": "An original idea"}}, 2),
        ):
            with self.subTest(route=route), ExitStack() as stack:
                quote_button, _ = await self.button_pair(route, params)
                stack.enter_context(patch.object(bot, "get_balance", return_value=300))
                quota = stack.enter_context(patch.object(bot, "_tg_consume_free_tts_or_notify", new=AsyncMock(return_value=True)))
                stack.enter_context(patch.object(bot, "_tg_generation_index_enabled", return_value=False))
                debit = stack.enter_context(patch.object(bot, "add_tokens", new=Mock()))
                enqueue = stack.enter_context(patch.object(bot, "enqueue_telegram_repeat_once", new=AsyncMock()))
                await self.press(quote_button)
                self.assertIn(f"Стоимость: {expected} ток.", self.send.await_args.args[1])
                debit.assert_not_called()
                quota.assert_not_awaited()
                enqueue.assert_not_awaited()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                enqueue.assert_awaited_once()
                if expected:
                    debit.assert_called_once()
                    self.assertEqual(debit.call_args.args, (self.user, -expected))
                else:
                    debit.assert_not_called()
                    quota.assert_awaited_once()

    async def test_photo_variants_quote_and_schedule_only_once(self):
        for route in ("gpt_image_2_kie", "seedream_5_pro", "nano_banana_3"):
            with self.subTest(route=route), ExitStack() as stack:
                first, _ = await self.button_pair(route, {"prompt": "An image", "resolution": "2K", "aspect_ratio": "16:9"})
                stack.enter_context(patch.object(bot, "get_balance", return_value=300))
                if route == "nano_banana_3":
                    stack.enter_context(patch.multiple(
                        bot, _nano_banana_3_telegram_status=Mock(return_value={"available": True, "generation_enabled": True}),
                        nb3_quote_tokens=Mock(return_value=5), resolve_billing_user_id=Mock(return_value=self.user),
                        prepare_nb3_charge=Mock(return_value=SimpleNamespace(ref_id=str(uuid4()), fingerprint="fixture")),
                    ))
                    debit = stack.enter_context(patch.object(bot, "charge_nb3_once"))
                    enqueue = stack.enter_context(patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock))
                else:
                    name = "_gpt_image_2_kie_user_cost" if route == "gpt_image_2_kie" else "_seedream_5_pro_user_cost"
                    stack.enter_context(patch.object(bot, name, return_value=5))
                    stack.enter_context(patch.object(bot, "acquire_generation_lock", new=AsyncMock(return_value=True)))
                    debit = stack.enter_context(patch.object(bot, "add_tokens"))
                    enqueue = stack.enter_context(patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock))
                await self.press(first)
                self.assertIn("Стоимость: 5 ток.", self.send.await_args.args[1])
                debit.assert_not_called()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                debit.assert_called_once()
                enqueue.assert_awaited_once()
                self.assertEqual(enqueue.await_args.args[0]["charge_tokens"], 5)

    async def test_repeat_enqueue_writes_at_most_one_entry(self):
        job = {"job_id": uuid4().hex, "kind": "fixture"}
        queue = f"repeat-ci-{uuid4().hex}"
        queue_key = queue_redis._queue_key(queue)
        async def clean_queue():
            await self.redis.delete(queue_key)
        self.addAsyncCleanup(clean_queue)
        await asyncio.gather(*[
            queue_redis.enqueue_telegram_repeat_once(job, queue_name=queue) for _ in range(3)
        ])
        self.assertEqual(await self.redis.llen(queue_key), 1)

    async def test_grok_and_sora_quote_before_debit_and_use_one_queue_entry(self):
        variants = (
            ("grok", {"model": bot.GROK_LEGACY_MODEL, "prompt": "City at blue hour",
                      "mode": "text_to_video", "duration": 6, "resolution": "480p", "aspect_ratio": "16:9"},
             "tg_grok_video_run", bot.grok_tokens_for_duration(6, "480p")),
            ("grok", {"model": bot.GROK15_MODEL, "prompt": "A toy car", "mode": "image_to_video",
                      "duration": 5, "resolution": "480p", "aspect_ratio": "16:9", "start_frame_url": "https://example.test/ref.jpg"},
             "tg_grok_video_run", bot.grok15_tokens_for_duration(5, "480p")),
            ("sora", {"model": "sora-2", "prompt": "Paper boat", "duration": 8, "aspect_ratio": "9:16"},
             "sora_video", 10),
        )
        for route, settings, job_type, cost in variants:
            with (
                self.subTest(route=route, model=settings["model"]),
                patch.object(bot, "get_balance", return_value=1000),
                patch.object(bot, "add_tokens") as debit,
                patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
            ):
                first, _ = await self.button_pair(route, settings)
                await self.press(first)
                self.assertIn(f"Стоимость: {cost} ток.", self.send.await_args.args[1])
                debit.assert_not_called()
                enqueue.assert_not_awaited()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                debit.assert_called_once_with(
                    self.user, -cost, reason="grok_video" if route == "grok" else "sora_video",
                    ref_id=debit.call_args.kwargs["ref_id"], ledger_id=debit.call_args.kwargs["ref_id"],
                    meta={"surface": "telegram", "origin": "telegram_repeat"},
                )
                enqueue.assert_awaited_once()
                job = enqueue.await_args.args[0]
                self.assertEqual(job.get("kind") or job["type"], job_type)
                self.assertEqual(job["charge_ref_id"], debit.call_args.kwargs["ref_id"])
                if settings.get("start_frame_url"):
                    self.assertEqual(job["start_frame_url"], settings["start_frame_url"])

    async def test_nano_pro_quotes_pack_or_fraction_and_reserves_only_once(self):
        for resolution, display in (("1K", "1 изображение из пакета"), ("2K", "0,6 ток."), ("4K", "2 ток.")):
            with (
                self.subTest(resolution=resolution),
                patch.object(bot.nano_banana_pro_billing, "pricing_enabled", return_value=True),
                patch.object(bot.nano_banana_pro_billing, "reserve", return_value=self.user) as reserve,
                patch.object(bot, "get_balance", return_value=20),
                patch.object(bot, "add_tokens") as debit,
                patch.object(bot, "enqueue_nano_pro", new_callable=AsyncMock) as enqueue,
            ):
                first, _ = await self.button_pair("nano_banana_pro_new", {"prompt": "A fox", "resolution": resolution})
                await self.press(first)
                self.assertIn(f"Стоимость: {display}", self.send.await_args.args[1])
                reserve.assert_not_called()
                debit.assert_not_called()
                enqueue.assert_not_awaited()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                enqueue.assert_awaited_once()
                job = enqueue.await_args.args[0]
                if resolution == "4K":
                    reserve.assert_not_called()
                    debit.assert_called_once()
                    self.assertEqual(debit.call_args.args, (self.user, -2))
                else:
                    debit.assert_not_called()
                    reserve.assert_called_once_with(self.user, job["job_id"], resolution)
                    self.assertEqual(job["nbp_billing_user_id"], self.user)

    async def test_midjourney_edit_keeps_settings_and_does_not_reuse_old_prompt(self):
        _, edit = await self.button_pair("midjourney", {
            "model": "midjourney-v7", "aspect_ratio": "3:2", "speed_mode": "fast",
            "prompt": "Old prompt", "run_prompt": "Old prompt --ar 3:2", "mj_action": "generate",
            "settings": {"stylize": 150},
        })
        with (
            patch.object(bot, "_midjourney_user_cost", return_value=3),
            patch.object(bot, "ensure_user_row"),
            patch.object(bot, "get_balance", return_value=20),
            patch.object(bot, "add_tokens") as debit,
            patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(edit)
            message = {**self.callback(edit)["message"], "from": {"id": self.user}, "message_id": 987,
                       "text": "New prompt", "reply_to_message": {"text": self.send.await_args.args[1], "from": {"is_bot": True}}}
            await repeat.handle_message(message, self.send, bot._launch_tg_generation_repeat)
            self.assertIn("Стоимость: 3 ток.", self.send.await_args.args[1])
            debit.assert_not_called()
            confirm = self.quote()
            await asyncio.gather(self.press(confirm), self.press(confirm))
            debit.assert_called_once()
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual((job["prompt"], job["aspect_ratio"], job["settings"]["stylize"]), ("New prompt", "3:2", 150))
            self.assertIn("New prompt", job["run_prompt"])
            self.assertNotIn("Old prompt", job["run_prompt"])

    async def test_udio_keeps_free_or_paid_price_and_existing_audio_provider(self):
        for paid in (False, True):
            with (
                self.subTest(paid=paid),
                patch.object(bot, "_tg_generation_index_enabled", return_value=False),
                patch.object(bot, "get_balance", return_value=20),
                patch.object(bot, "add_tokens") as debit,
                patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
            ):
                first, _ = await self.button_pair("udio", {
                    "settings": {"ai": "udio", "provider": "piapi", "gpt_description_prompt": "Original ambient"},
                    "udio_paid": paid,
                })
                await self.press(first)
                self.assertIn(f"Стоимость: {2 if paid else 0} ток.", self.send.await_args.args[1])
                debit.assert_not_called()
                enqueue.assert_not_awaited()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                self.assertEqual(debit.call_count, int(paid))
                enqueue.assert_awaited_once()
                job = enqueue.await_args.args[0]
                self.assertEqual((job["ai"], job["provider"], job["type"]), ("udio", "piapi", "music_piapi"))
                self.assertEqual(job["payload_api"]["input"]["gpt_description_prompt"], "Original ambient")

    async def test_older_photo_routes_quote_current_plan_and_keep_references(self):
        for route in ("nano_banana", "nano_banana_2", "nano_banana_2_lite", "seedream_45_single"):
            cost = 0 if route in {"nano_banana", "nano_banana_2_lite"} else 1
            with (
                self.subTest(route=route),
                patch.object(bot, "_nano_banana_basic_is_included_for_user", return_value=True),
                patch.object(bot, "get_balance", return_value=20),
                patch.object(bot, "add_tokens") as debit,
                patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
            ):
                first, _ = await self.button_pair(route, {"prompt": "Watercolor", "photo_file_id": "source"})
                await self.press(first)
                self.assertIn(f"Стоимость: {cost} ток.", self.send.await_args.args[1])
                debit.assert_not_called()
                enqueue.assert_not_awaited()
                confirm = self.quote()
                await asyncio.gather(self.press(confirm), self.press(confirm))
                self.assertEqual(debit.call_count, cost)
                enqueue.assert_awaited_once()
                job = enqueue.await_args.args[0]
                self.assertEqual((job["type"], job["photo_file_id"], job["cost"]), (route, "source", cost))

    async def test_omni_flash_video_edit_keeps_source_and_charges_one_current_quote(self):
        settings = {
            "prompt": "Change the lighting", "mode": "video_edit", "duration": 8, "resolution": "1080p",
            "aspect_ratio": "16:9", "source_video_upload_id": "my-owned-upload", "source_video_end": 6,
            "reference_image_urls": ["https://example.test/photo.jpg"],
        }
        first, _ = await self.button_pair("omni_flash", settings)
        cost = bot.gemini_omni_tokens_for_run("video_edit", 8, "1080p")
        with (
            patch.object(bot, "get_balance", return_value=1000),
            patch.object(bot, "add_tokens") as debit,
            patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(first)
            self.assertIn(f"Стоимость: {cost} ток.", self.send.await_args.args[1])
            debit.assert_not_called()
            confirm = self.quote()
            await asyncio.gather(self.press(confirm), self.press(confirm))
            debit.assert_called_once()
            self.assertEqual(debit.call_args.args, (self.user, -cost))
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual((job["mode"], job["source_video_upload_id"], job["source_video_end"]),
                             ("video_edit", "my-owned-upload", 6))

    async def test_seedance_20_defers_provider_selection_and_submits_once(self):
        model = "seedance-kie-480p"
        first, _ = await self.button_pair("seedance_kie", {
            "seedance_model": model, "task_type": "seedance-2-fast", "mode": "omni_reference",
            "prompt": "Clouds moving", "duration": 5, "aspect_ratio": "16:9",
            "video_file_ids": ["previous-reference"], "video_durations_sec": [5],
        })
        cost = bot.seedance_kie_tokens_for_duration(model, 5, input_video_duration_sec=5)
        with (
            patch.object(bot, "get_balance", return_value=1000),
            patch.object(bot, "add_tokens") as debit,
            patch.object(bot.seedance_standard_toapis, "choose_backend", new=AsyncMock(return_value="kie")) as backend,
            patch.object(bot, "enqueue_telegram_repeat_once", new_callable=AsyncMock) as enqueue,
        ):
            await self.press(first)
            self.assertIn(f"Стоимость: {cost} ток.", self.send.await_args.args[1])
            backend.assert_not_awaited()
            debit.assert_not_called()
            confirm = self.quote()
            await asyncio.gather(self.press(confirm), self.press(confirm))
            debit.assert_called_once()
            self.assertEqual(debit.call_args.args, (self.user, -cost))
            backend.assert_awaited_once_with("seedance_kie", model)
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual((job["video_file_ids"], job["seedance_backend"]), (["previous-reference"], "kie"))
