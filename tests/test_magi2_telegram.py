
from io import BytesIO
from starlette.datastructures import UploadFile
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from starlette.datastructures import FormData

import magi2_telegram as bot


class Magi2TelegramTest(unittest.IsolatedAsyncioTestCase):
    async def test_repeat_uses_current_price_and_edit_preserves_model(self):
        generation_id = "20f21955-0a6a-48e1-82e2-3ca76a14f786"
        actor = {"id": 123}
        msg = {"chat": {"id": 123, "type": "private"}, "from": actor, "message_id": 99}
        draft = {"model": bot.magi.MODEL_25, "duration": 5, "prompt": "Paper boat",
                 "resolution": "720p", "price": 3, "photo": None,
                 "video_file_id": "original", "reference_ms": 5000}
        saved = {}
        redis, send = AsyncMock(), AsyncMock()
        redis.set.side_effect = lambda key, value, **_: saved.setdefault(key, value)
        redis.get.side_effect = saved.get
        with (
            patch.object(bot, "get_redis", return_value=redis),
            patch.object(bot, "get_balance", return_value=20),
            patch.object(bot.workspace, "magi25_enabled", return_value=True),
            patch.object(bot.workspace, "submit", new_callable=AsyncMock) as submit,
        ):
            rows = (await bot.completed_repeat_markup(123, generation_id, draft))["reply_markup"]["inline_keyboard"]
            again, edit = [row[0]["callback_data"] for row in rows]
            stranger = {"id": 456}
            await bot.handle_callback(
                {"message": {"chat": {"id": 456, "type": "private"}}, "from": stranger, "data": again, "id": "other"},
                send, AsyncMock(),
            )
            self.assertNotIn("reply_markup", send.await_args.kwargs)
            await bot.handle_callback({"message": msg, "from": actor, "data": again, "id": "same"}, send, AsyncMock())
            self.assertEqual(send.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"], "Запустить за 12 ток.")
            await bot.handle_callback({"message": msg, "from": actor, "data": edit, "id": "edit"}, send, AsyncMock())
            question = send.await_args.args[1]
            self.assertTrue(send.await_args.kwargs["reply_markup"]["force_reply"])
            await bot.handle_message({**msg, "text": "New prompt", "photo": [{"file_id": "new-photo"}],
                                      "reply_to_message": {"from": {"is_bot": True}, "text": question}}, send)
            self.assertEqual(send.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"], "Запустить за 7 ток.")
            edited = json.loads(redis.set.await_args.args[1])
            self.assertEqual((edited["model"], edited["prompt"], edited["photo"]), (bot.magi.MODEL_25, "New prompt", "new-photo"))
            self.assertNotIn("video_file_id", edited)
            submit.assert_not_awaited()

    async def test_panel_magi25_reaches_confirmed_submission(self):
        for resolution in ("720p", "1080p", "4K"):
            with self.subTest(resolution=resolution):
                actor = {"id": 123}
                msg = {"chat": {"id": 123, "type": "private"}, "from": actor, "message_id": 99}
                settings = {"action": "open_magi2", "model": "magi-2.5", "duration": 5, "resolution": resolution}
                send, redis = AsyncMock(), AsyncMock()
                with patch.object(bot.workspace, "magi25_enabled", return_value=True), \
                     patch.object(bot, "get_balance", return_value=7), \
                     patch.object(bot, "get_redis", AsyncMock(return_value=redis)), \
                     patch.object(bot.workspace, "submit", AsyncMock(return_value={})) as submit:
                    await bot.handle_message({**msg, "web_app_data": {"data": json.dumps(settings)}}, send)
                    question = send.call_args.args[1]
                    await bot.handle_message({**msg, "text": "A paper boat", "reply_to_message": {
                        "from": {"is_bot": True}, "text": question}}, send)
                    callback = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
                    redis.get.return_value = redis.set.call_args.args[1]
                    submit.assert_not_awaited()
                    await bot.handle_callback({"message": msg, "from": actor, "data": callback}, send, AsyncMock())
                    form = submit.call_args.args[0]
                    self.assertEqual((form["model"], form["resolution"], form["max_tokens"]), ("magi-2.5", resolution, "7"))

    async def test_site_25_worker_failure_refunds_once_on_replay(self):
        row = {}
        enqueue = AsyncMock()
        router = SimpleNamespace(
            supabase=object(), get_workspace_generation_row=lambda user, key: row or None,
            _insert_workspace_generation=row.update, _normalize_workspace_video_client_request_id=str,
            _parse_form_bool=bool, _update_workspace_generation=Mock(),
            _mark_workspace_generation_failed=lambda *args, **kwargs: row.update(status="failed"),
        )
        form = FormData({"model": "magi-2.5", "mode": "text_to_video", "duration": "5",
                         "resolution": "1080p", "prompt": "NABEX robot", "max_tokens": "7",
                         "client_request_id": "site-magi25"})
        provider = AsyncMock(side_effect=bot.workspace.transport.ToAPIsFailed("simulated rejection"))
        with patch("app.routers.web_workspace_api", router, create=True), \
             patch.dict("os.environ", {"NABEX_MAGI25_ENABLED": "1", "TOAPIS_MAGI25_KEY": "stub"}), \
             patch.object(bot.workspace.transport, "enqueue", enqueue), \
             patch.object(bot.workspace.transport, "run", provider), \
             patch.object(bot.workspace.shutil, "which", return_value="fixture"), \
             patch.object(bot.workspace, "_settle", side_effect=["charged", "refunded"]) as settle:
            await bot.workspace.submit(form, 42)
            job = enqueue.await_args.args[0]
            await bot.workspace.process(job)
            await bot.workspace.process(job)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(provider.await_count, 1)
        self.assertEqual(provider.await_args.kwargs["model"], "magi-2.5")
        self.assertEqual([(c.args[3], c.args[-1]) for c in settle.call_args_list],
                         [(7, "charge"), (7, "refund")])

    async def test_magi25_telegram_confirmation_preserves_model_through_queue(self):
        drafts = {}
        redis = AsyncMock()
        redis.set.side_effect = lambda key, value, **kwargs: drafts.setdefault(key, value)
        redis.get.side_effect = drafts.get
        enqueue = AsyncMock()
        router = SimpleNamespace(
            supabase=object(), get_workspace_generation_row=Mock(return_value=None),
            _insert_workspace_generation=Mock(), _normalize_workspace_video_client_request_id=str,
            _parse_form_bool=bool,
        )
        user = {"id": 123}
        message = {"from": user, "chat": {"type": "private", "id": 123}, "message_id": 19,
                   "text": "/magi25 5 NABEX robot"}
        send = AsyncMock()
        with patch.object(bot.workspace, "magi25_enabled", return_value=True), \
             patch.object(bot, "get_redis", AsyncMock(return_value=redis)), \
             patch.object(bot, "get_balance", return_value=99), \
             patch("app.routers.web_workspace_api", router, create=True), \
             patch.object(bot.workspace.transport, "enqueue", enqueue):
            self.assertTrue(await bot.handle_message(message, send))
            self.assertIn("MAGI‑2.5", send.call_args.args[1])
            enqueue.assert_not_awaited()
            button = send.call_args.kwargs["reply_markup"]["inline_keyboard"][0][0]
            await bot.handle_callback({"from": user, "message": message, "data": button["callback_data"]},
                                      send, AsyncMock())
        enqueue.assert_awaited_once()
        job, queue = enqueue.await_args.args
        self.assertEqual(queue, bot.workspace.transport.WEB_QUEUE)
        self.assertEqual(job["model"], "magi-2.5")
        self.assertEqual(job["telegram_chat_id"], 123)
        self.assertEqual(router._insert_workspace_generation.call_args.args[0]["model"], job["model"])
        self.assertIn(str(job["cost_tokens"]), button["text"])
        payload = bot.workspace.transport._payload(job["request"], "test", job["model"])
        self.assertEqual((payload["model"], payload["resolution"]), ("magi-2.5", "1080p"))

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

class TelegramReferenceButton(unittest.IsolatedAsyncioTestCase):
    async def test_five_second_quotes_without_starting(self):
        import magi2_telegram as chat
        workspace = chat.workspace

        actor = {"id": 4242}
        message = {"message_id": 101, "from": actor, "chat": dict(actor, type="private"),
                   "text": "/magi25 5 NABEX MAGI25 ROBOT"}
        send, redis = AsyncMock(), AsyncMock()
        self.enterContext(patch.object(chat, "get_balance", return_value=30))
        self.enterContext(patch.object(chat, "get_redis", AsyncMock(return_value=redis)))
        self.enterContext(patch.object(workspace, "magi25_enabled", return_value=True))
        submit = self.enterContext(patch.object(workspace, "submit", new_callable=AsyncMock))
        await chat.handle_message(message, send)
        def button():
            return send.await_args.kwargs["reply_markup"]["inline_keyboard"][0][0]["text"]
        self.assertEqual(button(), "Запустить за 7 ток.")
        attachment = UploadFile(BytesIO(b"test video"), filename="reference.mp4")
        self.enterContext(patch.object(chat, "_video_file", AsyncMock(return_value=attachment)))
        self.enterContext(patch.object(workspace, "_reference_duration_ms", AsyncMock(return_value=5000)))
        message.update(message_id=102, caption=message.pop("text"), video={"file_id": "test-video"})
        await chat.handle_message(message, send)
        self.assertEqual(button(), "Запустить за 12 ток.")
        import json
        self.assertEqual(json.loads(redis.set.await_args.args[1])["reference_ms"], 5000)
        submit.assert_not_awaited()
