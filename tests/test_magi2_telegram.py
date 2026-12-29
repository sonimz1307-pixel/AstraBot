import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from starlette.datastructures import FormData

import magi2_telegram as bot


class Magi2TelegramTest(unittest.IsolatedAsyncioTestCase):
    async def test_insert_error_reconciles_same_site_job_without_enqueue(self):
        lookup = Mock(side_effect=[None, httpx.ReadError("read failed"), {"status": "completed"}])
        router = SimpleNamespace(
            supabase=object(), get_workspace_generation_row=lookup,
            _insert_workspace_generation=Mock(side_effect=httpx.ReadTimeout("insert response lost")),
            _normalize_workspace_video_client_request_id=str, _parse_form_bool=bool,
            _workspace_video_idempotent_replay=Mock(return_value={"idempotent_replay": True}),
        )
        form = FormData({"model": bot.magi.MODEL, "mode": "text_to_video", "duration": "5",
                         "prompt": "Synthetic robot", "max_tokens": "7", "client_request_id": "site-fixture"})
        with patch("app.routers.web_workspace_api", router, create=True), \
             patch.object(bot.workspace, "enabled", return_value=True), \
             patch.object(bot.workspace.transport, "enqueue", new_callable=AsyncMock) as enqueue:
            result = await bot.workspace.submit(form, 42)
        self.assertTrue(result["idempotent_replay"])
        router._insert_workspace_generation.assert_called_once()
        generation_id = router._insert_workspace_generation.call_args.args[0]["id"]
        self.assertEqual(lookup.call_args_list, [((42, generation_id), {})] * 3)
        enqueue.assert_not_awaited()

    async def test_repeated_run_button_with_read_error_enqueues_once(self):
        nonce = "a" * 32
        callback = {"from": {"id": 42}, "message": {"chat": {"id": 42, "type": "private"}},
                    "data": "magi2:run:" + nonce}
        draft = {"duration": 5, "resolution": "1080p", "price": 7,
                 "prompt": "Synthetic robot", "photo": None}
        redis = AsyncMock()
        redis.get.return_value = json.dumps(draft)
        rows = {}
        insert = Mock(side_effect=lambda row: rows.update({row["id"]: row}))
        reads = []

        def lookup(uid, generation_id):
            reads.append((uid, generation_id))
            if len(reads) in (1, 3):
                raise httpx.ReadError("synthetic read failure")
            return rows.get(generation_id)

        router = SimpleNamespace(
            supabase=object(), get_workspace_generation_row=lookup, _insert_workspace_generation=insert,
            _normalize_workspace_video_client_request_id=str, _parse_form_bool=bool,
            _workspace_video_idempotent_replay=Mock(return_value={"idempotent_replay": True}),
        )
        send, download = AsyncMock(), AsyncMock()
        with patch("app.routers.web_workspace_api", router, create=True), \
             patch.object(bot, "get_redis", AsyncMock(return_value=redis)), \
             patch("queue_redis.reliable_job_was_enqueued", new_callable=AsyncMock, return_value=True) as admitted, \
             patch.object(bot.workspace.transport, "enqueue", new_callable=AsyncMock) as enqueue:
            for _ in range(2):
                self.assertTrue(await bot.handle_callback(callback, send, download))
        insert.assert_called_once()
        enqueue.assert_awaited_once()
        job, queue = enqueue.await_args.args
        self.assertEqual(reads, [(42, job["generation_id"])] * 4)
        self.assertEqual(job["telegram_chat_id"], 42)
        admitted.assert_awaited_once_with(queue_name=queue, job_id=job["generation_id"])
        download.assert_not_awaited()
        self.assertIn("уже принят", send.await_args.args[1])

    async def test_channel_deep_link_opens_duration_choices_without_starting_generation(self):
        message = {"chat": {"id": 123, "type": "private"}, "from": {"id": 123}}
        send = AsyncMock()
        with patch.object(bot.workspace, "submit", new_callable=AsyncMock) as submit:
            self.assertTrue(await bot.handle_message({**message, "text": "/start magi2"}, send))
            keyboard = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0]
            self.assertEqual(keyboard[0]["callback_data"], "magi2:duration:5")
            send.reset_mock()
            self.assertFalse(await bot.handle_message({**message, "text": "/start partner"}, send))
            send.assert_not_awaited()
            submit.assert_not_awaited()

    async def test_transient_generation_read_retries_without_duplicate_enqueue(self):
        read_generation = Mock(side_effect=[httpx.ReadError("Temporary connection failure"), None])
        insert = Mock()
        router = SimpleNamespace(
            supabase=object(),
            get_workspace_generation_row=read_generation,
            _insert_workspace_generation=insert,
            _normalize_workspace_video_client_request_id=str,
            _parse_form_bool=bool,
        )
        form = FormData({
            "model": bot.magi.MODEL, "mode": "text_to_video", "duration": "5", "resolution": "4K",
            "prompt": "Paper boat on calm water", "max_tokens": "7", "client_request_id": "magi2-fixture",
        })
        with patch("app.routers.web_workspace_api", router, create=True), \
             patch.object(bot.workspace.transport, "enqueue", new_callable=AsyncMock) as enqueue:
            result = await bot.workspace.submit(form, 123, telegram_chat_id=123)

        attempt = ((123, result["generation_id"]), {})
        self.assertEqual(read_generation.call_args_list, [attempt, attempt])
        insert.assert_called_once()
        enqueue.assert_awaited_once()
        self.assertEqual((result["status"], result["cost_tokens"]), ("queued", 7))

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
