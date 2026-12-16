import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

import main as bot


class NanoBanana3TelegramWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def _post_sequence(self, client, user_id, texts, start_message_id=1):
        response = None
        for message_id, text in enumerate(texts, start=start_message_id):
            response = await client.post("/webhook/test-webhook", json={
                "message": {
                    "message_id": message_id,
                    "from": {"id": user_id},
                    "chat": {"id": user_id, "type": "private"},
                    "text": text,
                },
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True})
        return response

    async def test_enabled_nano_banana_3_reaches_existing_reliable_queue(self):
        charge = SimpleNamespace(
            user_id=201,
            ref_id="b5d8f6c4-5c12-4c0f-a0de-51a0bbf9d78c",
            amount=5,
            fingerprint="test-fingerprint",
            model="nano-banana-3",
            resolution="2K",
        )
        with (
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "WEBHOOK_SECRET", "test-webhook"),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_seedance25_update_needs_shared_lookup", return_value=False),
            patch.object(bot, "_nano_banana_3_telegram_status", return_value={
                "available": True,
                "generation_enabled": True,
                "tokens": {"1K": 3, "2K": 5, "4K": 8, "8K": 12},
            }),
            patch.object(bot, "nb3_quote_tokens", side_effect=lambda resolution: {"1K": 3, "2K": 5, "4K": 8, "8K": 12}[str(resolution).upper()]),
            patch.object(bot, "resolve_billing_user_id", return_value=201),
            patch.object(bot, "prepare_nb3_charge", return_value=charge) as prepare,
            patch.object(bot, "charge_nb3_once", return_value=charge.ref_id) as charge_once,
            patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bot.app),
                base_url="http://test",
            ) as client:
                await self._post_sequence(
                    client,
                    201,
                    ["Фото будущего", "🍌 Nano Banana 3", "Текст→Картинка"],
                )
                for index, callback_data in enumerate(
                    ("nb3:res:2K", "nb3:aspect:16:9", "nb3:background:transparent", "nb3:format:webp"),
                    start=1,
                ):
                    callback = await client.post("/webhook/test-webhook", json={
                        "callback_query": {
                            "id": f"nb3-callback-{index}",
                            "from": {"id": 201},
                            "message": {"message_id": 3, "chat": {"id": 201, "type": "private"}},
                            "data": callback_data,
                        },
                    })
                    self.assertEqual(callback.json(), {"ok": True})
                await self._post_sequence(client, 201, ["A test image"], start_message_id=4)

            prepare.assert_called_once()
            charge_once.assert_called_once_with(bot.billing_supabase, charge)
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual(job["kind"], "telegram_nano_banana_3_run")
            self.assertEqual(job["provider"], "nano_banana_3")
            self.assertEqual(job["model"], "nano-banana-3")
            self.assertEqual(job["mode"], "text_to_image")
            self.assertEqual(job["billing_user_id"], 201)
            self.assertEqual(job["charge_tokens"], 5)
            self.assertEqual(job["charge_ref_id"], charge.ref_id)
            self.assertEqual(job["resolution"], "2K")
            self.assertEqual(job["aspect_ratio"], "16:9")
            self.assertEqual(job["background"], "transparent")
            self.assertEqual(job["output_format"], "webp")
            self.assertEqual(job["surface"], "telegram")

    async def test_disabled_nano_banana_3_never_charges_or_enqueues(self):
        with (
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "WEBHOOK_SECRET", "test-webhook"),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_seedance25_update_needs_shared_lookup", return_value=False),
            patch.object(bot, "_nano_banana_3_telegram_status", return_value={
                "available": True,
                "generation_enabled": False,
                "tokens": {"1K": 3},
            }),
            patch.object(bot, "prepare_nb3_charge") as prepare,
            patch.object(bot, "charge_nb3_once") as charge_once,
            patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bot.app),
                base_url="http://test",
            ) as client:
                await self._post_sequence(
                    client,
                    202,
                    ["Фото будущего", "🍌 Nano Banana 3", "Текст→Картинка", "A test image"],
                )

            prepare.assert_not_called()
            charge_once.assert_not_called()
            enqueue.assert_not_awaited()

    def test_nano_banana_3_resolution_buttons_fit_mobile_rows(self):
        prices = {"1K": 2, "2K": 3, "4K": 5, "8K": 9}
        with patch.object(bot, "nb3_quote_tokens", side_effect=lambda value: prices[str(value).upper()]):
            keyboard = bot._nano_banana_3_settings_inline_kb({"resolution": "1K"})

        resolution_rows = keyboard["inline_keyboard"][:4]
        self.assertEqual([len(row) for row in resolution_rows], [1, 1, 1, 1])
        self.assertEqual(
            [[button["text"] for button in row] for row in resolution_rows],
            [
                ["✅ 1K · 2 ток."],
                ["2K · 3 ток."],
                ["4K · 5 ток."],
                ["8K · 9 ток."],
            ],
        )
        self.assertEqual(
            [[button["callback_data"] for button in row] for row in resolution_rows],
            [
                ["nb3:res:1K"],
                ["nb3:res:2K"],
                ["nb3:res:4K"],
                ["nb3:res:8K"],
            ],
        )

    async def test_start_greeting_uses_current_photo_model_names(self):
        send_message = AsyncMock()
        with (
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "WEBHOOK_SECRET", "test-webhook"),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_seedance25_update_needs_shared_lookup", return_value=False),
            patch.object(bot, "_set_mode"),
            patch.object(bot, "grant_welcome_bonus_once", return_value=False),
            patch.object(bot, "_help_menu_for", return_value={}),
            patch.object(bot, "tg_send_message", new=send_message),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bot.app),
                base_url="http://test",
            ) as client:
                await self._post_sequence(client, 203, ["/start"])

        welcome = [
            call.args[1]
            for call in send_message.await_args_list
            if len(call.args) > 1 and isinstance(call.args[1], str) and call.args[1].startswith("Привет!")
        ]
        self.assertEqual(len(welcome), 1)
        self.assertIn("GPT Image 2.6", welcome[0])
        self.assertIn("Nano Banana 3", welcome[0])
        self.assertNotIn("GPT Image 2.0", welcome[0])


if __name__ == "__main__":
    unittest.main()
