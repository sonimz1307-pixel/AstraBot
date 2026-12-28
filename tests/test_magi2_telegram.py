import json
import unittest
from unittest.mock import AsyncMock, patch

import magi2_telegram as bot


class Magi2TelegramTest(unittest.IsolatedAsyncioTestCase):
    async def test_mini_app_selection_passes_duration_and_export_to_chat_quote(self):
        send = AsyncMock()
        actor = {"id": 123}
        chat = {"id": 123, "type": "private"}
        event = {"chat": chat, "from": actor, "web_app_data": {"data": json.dumps({
            "action": "open_magi2", "duration": 15, "resolution": "4K",
        })}}
        submit = AsyncMock()
        redis = AsyncMock()
        with patch.object(bot.workspace, "submit", submit), \
             patch.object(bot, "get_redis", AsyncMock(return_value=redis)), \
             patch.object(bot, "get_balance", return_value=25) as balance:
            self.assertTrue(await bot.handle_message(event, send))
            prompt = send.call_args.args[1]
            self.assertIn("15 сек. · 4K", prompt)
            self.assertIn("21 ток.", prompt)
            balance.assert_not_called()
            self.assertTrue(await bot.handle_message({
                "chat": chat, "from": actor, "message_id": 99, "text": "Синий бумажный кораблик",
                "reply_to_message": {"from": {"is_bot": True}, "text": prompt},
            }, send))
        self.assertIn("15 сек. · 4K", send.call_args.args[1])
        self.assertEqual(send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"], "Запустить за 21 ток.")
        submit.assert_not_awaited()

    async def test_quote_precedes_submit_and_matches_shared_price(self):
        draft_store = {}
        redis = AsyncMock()
        redis.set.side_effect = lambda key, data, **_: draft_store.setdefault(key, data)
        redis.get.side_effect = draft_store.get
        submit = AsyncMock(return_value={"cost_tokens": 7, "generation_id": "fixture"})
        send = AsyncMock()
        actor = {"id": 123}
        message = {"chat": {"id": 123, "type": "private"}, "from": actor, "message_id": 9,
                   "text": "/magi2 5 4K A paper sailboat on calm water."}
        with patch.object(bot, "get_redis", AsyncMock(return_value=redis)), \
             patch.object(bot, "get_balance", return_value=14), patch.object(bot.workspace, "submit", submit):
            self.assertTrue(await bot.handle_message(message, send))
            submit.assert_not_awaited()
            self.assertIn("Стоимость: 7 ток.", send.call_args.args[1])
            self.assertIn("Баланс NABEX: 14 ток.", send.call_args.args[1])
            callback_data = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            outsider = {"from": {"id": 321}, "message": message, "data": callback_data}
            self.assertTrue(await bot.handle_callback(outsider, send, AsyncMock()))
            submit.assert_not_awaited()
            self.assertTrue(await bot.handle_callback(
                {"from": actor, "message": message, "data": callback_data}, send, AsyncMock(),
            ))
        form, user_id = submit.call_args.args
        self.assertEqual((user_id, submit.call_args.kwargs["telegram_chat_id"]), (123, 123))
        self.assertEqual((form["max_tokens"], form["resolution"], form["duration"]), ("7", "4K", "5"))
