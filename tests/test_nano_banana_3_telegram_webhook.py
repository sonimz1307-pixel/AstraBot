import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

import main as bot


class NanoBanana3TelegramWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def _post_sequence(self, client, user_id, texts):
        response = None
        for message_id, text in enumerate(texts, start=1):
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
            amount=3,
            fingerprint="test-fingerprint",
            model="nano-banana-3",
            resolution="1K",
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
            patch.object(bot, "nb3_quote_tokens", return_value=3),
            patch.object(bot, "resolve_billing_user_id", return_value=201),
            patch.object(bot, "prepare_nb3_charge", return_value=charge) as prepare,
            patch.object(bot, "charge_nb3_once", return_value=charge.ref_id) as charge_once,
            patch.object(bot, "enqueue_nb3_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bot.app),
                base_url="http://test",
            ) as client:
                await self._post_sequence(
                    client,
                    201,
                    ["Фото будущего", "🍌 Nano Banana 3", "Текст→Картинка", "A test image"],
                )

            prepare.assert_called_once()
            charge_once.assert_called_once_with(bot.billing_supabase, charge)
            enqueue.assert_awaited_once()
            job = enqueue.await_args.args[0]
            self.assertEqual(job["kind"], "telegram_nano_banana_3_run")
            self.assertEqual(job["provider"], "nano_banana_3")
            self.assertEqual(job["model"], "nano-banana-3")
            self.assertEqual(job["mode"], "text_to_image")
            self.assertEqual(job["billing_user_id"], 201)
            self.assertEqual(job["charge_tokens"], 3)
            self.assertEqual(job["charge_ref_id"], charge.ref_id)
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


if __name__ == "__main__":
    unittest.main()
