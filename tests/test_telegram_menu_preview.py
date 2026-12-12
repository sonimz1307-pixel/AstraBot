import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

import telegram_menu_preview as preview


send_telegram = preview._telegram


class TelegramMenuPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {
            "NABEX_TELEGRAM_PREVIEW_WEBHOOK_SECRET": "preview-secret",
            "RENDER_EXTERNAL_URL": "https://nabex-preview.onrender.com",
        }))
        self.telegram = self.enterContext(patch.object(preview, "_telegram", new_callable=AsyncMock))
        self.live_update = self.enterContext(patch.object(preview.bot, "process_telegram_update", new_callable=AsyncMock))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=preview.app), base_url="http://test",
        ))

    async def send(self, **content):
        response = await self.client.post("/webhook/preview-secret", json={"message": {
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            **content,
        }})
        self.assertEqual(response.status_code, 200)
        self.live_update.assert_not_awaited()
        return self.telegram.await_args.args[1]

    async def test_real_model_keyboard_and_stage_music_origin(self):
        home = await self.send(text="/start@PreviewBot")
        self.assertEqual(home["reply_markup"]["keyboard"][1][0]["web_app"]["url"],
                         "https://nabex-preview.onrender.com/webapp/music")
        models = await self.send(text="Фото будущего")
        self.assertEqual(models["reply_markup"], preview.bot._photo_future_menu_keyboard())
        for model in ("✨ GPT Image 2.6 Flare", "✨ GPT Image 2.6 Sunburst", "🍌 Nano Banana 3", "Seedream 5.0 Pro"):
            with self.subTest(model=model):
                reply = await self.send(text=model)
                self.assertIn({"text": "Картинка→Картинка"}, reply["reply_markup"]["keyboard"][1])
        prompt = await self.send(text="Generate something")
        self.assertEqual(prompt["text"], preview.NOTICE)

    async def test_music_form_reports_only_the_selected_model(self):
        reply = await self.send(web_app_data={"data": json.dumps({
            "type": "music_settings", "ai": "suno", "suno_model": "V6_WILD",
            "gpt_description_prompt": "Any prompt",
        })})
        self.assertIn("V6_WILD", reply["text"])
        self.assertNotIn("Any prompt", reply["text"])

    async def test_callbacks_and_payments_never_use_the_live_bot_handler(self):
        callback = await self.client.post("/webhook/preview-secret", json={"callback_query": {
            "id": "test-callback", "from": {"id": 123}, "data": "topup:menu",
            "message": {"chat": {"id": 123, "type": "private"}},
        }})
        self.assertEqual(callback.status_code, 200)
        self.assertEqual(self.telegram.await_args.args[0], "answerCallbackQuery")
        self.telegram.reset_mock()
        payment = await self.client.post("/webhook/preview-secret", json={"pre_checkout_query": {"id": "fixture"}})
        self.assertEqual(payment.status_code, 200)
        self.telegram.assert_not_awaited()
        self.live_update.assert_not_awaited()

    async def test_preview_serves_music_and_health_but_no_generation_or_billing_routes(self):
        music = await self.client.get("/webapp/music")
        self.assertIn('<body data-telegram-menu-preview="1">', music.text)
        self.assertEqual(music.headers["cache-control"], "no-store")
        health = await self.client.get("/api/workspace/health")
        self.assertEqual(health.json(), {"ok": True, "service": "telegram_menu_preview"})
        for path in ("/api/songwriter_lyrics", "/api/workspace/image/run", "/api/workspace/music/generate", "/api/yookassa/webhook"):
            response = await self.client.post(path, json={})
            self.assertEqual(response.status_code, 404, path)

    async def test_rejects_bad_webhook_secret_and_missing_origin(self):
        invalid = await self.client.post("/webhook/wrong", json={})
        self.assertEqual(invalid.status_code, 403)
        self.telegram.assert_not_awaited()
        with patch.dict(os.environ, {"RENDER_EXTERNAL_URL": ""}):
            home = await self.send(text="/start")
            self.assertEqual(home["reply_markup"]["keyboard"], [[{"text": "Фото будущего"}]])

    async def test_never_uses_ordinary_bot_credentials_as_a_fallback(self):
        with patch.dict(os.environ, {
            "NABEX_TELEGRAM_PREVIEW_WEBHOOK_SECRET": "",
            "WEBHOOK_SECRET": "ordinary-secret",
            "NABEX_TELEGRAM_PREVIEW_BOT_TOKEN": "",
            "TELEGRAM_BOT_TOKEN": "fixture",
        }):
            response = await self.client.post("/webhook/ordinary-secret", json={})
            self.assertEqual(response.status_code, 403)
            with patch.object(preview, "ClientSession") as session:
                with self.assertRaises(HTTPException) as unavailable:
                    await send_telegram("sendMessage", {})
                self.assertEqual(unavailable.exception.status_code, 503)
                session.assert_not_called()
        self.telegram.assert_not_awaited()
