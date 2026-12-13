import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import main as bot


class GPTImage26TelegramWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_flare_and_sunburst_reach_queue_with_selected_model_and_tariff(self):
        settings = {
            "NABEX_GPT_IMAGE_26_TELEGRAM_ENABLED": "1",
            "GPT_IMAGE_26_FLARE_TOKENS": "2",
            "GPT_IMAGE_26_SUNBURST_TOKENS": "4",
        }
        with (
            patch.dict(os.environ, settings),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "WEBHOOK_SECRET", "test-webhook"),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_seedance25_update_needs_shared_lookup", return_value=False),
            patch.object(bot, "ensure_user_row"),
            patch.object(bot, "get_balance", return_value=10),
            patch.object(bot, "ledger_ref_exists", return_value=False),
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_image26_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
            patch.object(bot, "tg_answer_callback_query", new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bot.app),
                base_url="http://test",
            ) as client:
                for user, label, model, cost in (
                    (101, "GPT Image 2.6 Flare", "gpt-image-2.6-flare", 2),
                    (102, "GPT Image 2.6 Sunburst", "gpt-image-2.6-sunburst", 4),
                ):
                    with self.subTest(model=model):
                        enqueue.reset_mock()
                        charge.reset_mock()
                        response = await client.post("/webhook/test-webhook", json={
                            "message": {
                                "message_id": 1,
                                "from": {"id": user},
                                "chat": {"id": user, "type": "private"},
                                "text": label,
                            },
                        })
                        self.assertEqual(response.json(), {"ok": True})
                        for index, callback_data in enumerate(
                            ("gi26:aspect:3:2", "gi26:quality:high", "gi26:background:transparent", "gi26:format:webp"),
                            start=1,
                        ):
                            callback = await client.post("/webhook/test-webhook", json={
                                "callback_query": {
                                    "id": f"callback-{user}-{index}",
                                    "from": {"id": user},
                                    "message": {"message_id": 1, "chat": {"id": user, "type": "private"}},
                                    "data": callback_data,
                                },
                            })
                            self.assertEqual(callback.json(), {"ok": True})
                        for message_id, text in ((2, "Текст→Картинка"), (3, "A test image")):
                            response = await client.post("/webhook/test-webhook", json={
                                "message": {
                                    "message_id": message_id,
                                    "from": {"id": user},
                                    "chat": {"id": user, "type": "private"},
                                    "text": text,
                                },
                            })
                            self.assertEqual(response.json(), {"ok": True})

                        charge.assert_called_once()
                        self.assertEqual(charge.call_args.args, (user, -cost))
                        enqueue.assert_awaited_once()
                        job = enqueue.await_args.args[0]
                        self.assertEqual(job["kind"], "telegram_gpt_image_26_run")
                        self.assertEqual(job["model"], model)
                        self.assertEqual(job["charge_tokens"], cost)
                        self.assertEqual(job["charge_ref_id"], charge.call_args.kwargs["ref_id"])
                        self.assertEqual(job["aspect_ratio"], "3:2")
                        self.assertEqual(job["quality"], "high")
                        self.assertEqual(job["background"], "transparent")
                        self.assertEqual(job["output_format"], "webp")
