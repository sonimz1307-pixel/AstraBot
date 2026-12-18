import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import os
from httpx import ReadError
from app.services.telegram_generation_center import read_workspace_generation_preview, SOURCES, format_workspace_generation_preview, is_generation_center_entry


class FakeDB:
    def __init__(self, rows=None, failure=None):
        self.rows = rows or {}
        self.failure = failure
        self.calls = []

    def table(self, name):
        self.calls.append([name])
        return Query(self, name)


class Query:
    def __init__(self, db, name):
        self.db, self.name = db, name
        self.calls = db.calls[-1]

    def select(self, fields):
        self.calls.append(("select", fields))
        return self

    def eq(self, *args):
        self.calls.append(("eq", *args))
        return self

    def is_(self, *args):
        self.calls.append(("is", *args))
        return self

    def order(self, *args, **kwargs):
        self.calls.append(("order", args, kwargs))
        return self

    def limit(self, value):
        self.calls.append(("limit", value))
        return self

    def execute(self):
        if self.name == self.db.failure:
            raise RuntimeError("private database detail")
        return SimpleNamespace(data=self.db.rows.get(self.name, []))


def row(item_id, date, owner="101", **kwargs):
    return {"id": item_id, "user_id": owner, "created_at": date,
            "model": "model", "status": "completed", "origin": "workspace",
            **kwargs}


class GenerationCenterTests(unittest.TestCase):
    def test_category_filter_queries_only_selected_source(self):
        for category, (table, _) in SOURCES.items():
            with self.subTest(category=category):
                db = FakeDB({table: [row("selected", "2026-12-17T10:00:00Z")]})
                result = read_workspace_generation_preview(db, 101, category_filter=category)
                self.assertEqual(len(db.calls), 1)
                self.assertEqual(db.calls[0][0], table)
                self.assertEqual(result["items"][0]["category"], category)
                self.assertFalse(result["partial"])

    def test_invalid_category_filter_never_queries_database(self):
        db = FakeDB()
        for category in ("unknown", "", None, [], True):
            with self.assertRaises(ValueError):
                read_workspace_generation_preview(db, 101, category_filter=category)
        self.assertEqual(db.calls, [])

    def test_filtered_source_failure_is_not_empty_success(self):
        db = FakeDB(failure=SOURCES["video"][0])
        result = read_workspace_generation_preview(db, 101, category_filter="video")
        self.assertEqual(result["unavailable_categories"], ["video"])
        self.assertTrue(result["partial"])
        self.assertEqual(len(db.calls), 1)

    def test_transient_read_error_retries_once_with_same_owner(self):
        table = SOURCES["voice"][0]
        db = FakeDB({table: [row("voice", "2026-12-17T10:00:00Z")]})
        execute = Query.execute
        attempts = 0

        def flaky(query):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ReadError("private transport detail")
            return execute(query)

        with patch.object(Query, "execute", flaky):
            result = read_workspace_generation_preview(db, 101, category_filter="voice")
        self.assertFalse(result["partial"])
        self.assertEqual(result["items"][0]["id"], "voice")
        self.assertEqual(len(db.calls), 2)
        self.assertEqual(db.calls[0], db.calls[1])

    def test_persistent_read_errors_allow_only_one_retry_per_preview(self):
        db = FakeDB()
        with patch.object(Query, "execute", side_effect=ReadError("private transport detail")):
            result = read_workspace_generation_preview(db, 101)
        self.assertEqual(result["unavailable_categories"], list(SOURCES))
        self.assertEqual(len(db.calls), len(SOURCES) + 1)

    def test_late_read_error_does_not_retry(self):
        db = FakeDB()
        with patch.object(Query, "execute", side_effect=ReadError("private transport detail")), patch(
            "app.services.telegram_generation_center.monotonic", side_effect=[0.0, 1.6]
        ):
            result = read_workspace_generation_preview(db, 101, category_filter="voice")
        self.assertTrue(result["partial"])
        self.assertEqual(len(db.calls), 1)

    def test_select_only_owner_filter_and_bound(self):
        db = FakeDB()
        out = read_workspace_generation_preview(db, 101, 5)
        self.assertEqual(len(db.calls), 4)
        for calls in db.calls:
            self.assertIn(("eq", "user_id", "101"), calls)
            self.assertIn(("is", "deleted_at", "null"), calls)
            self.assertIn(("limit", 5), calls)
            fields = calls[1][1].split(",")
            self.assertNotIn("*", fields)
            self.assertNotIn("prompt", fields)
            self.assertNotIn("provider_task_id", fields)
        self.assertFalse(out["partial"])
        self.assertFalse(out["telegram_coverage_complete"])

    def test_combined_order_and_metadata_only(self):
        db = FakeDB({
            SOURCES["image"][0]: [row("i", "2026-12-17T10:00:00+02:00", prompt="private", image_url="secret")],
            SOURCES["music"][0]: [row("m", "2026-12-17T09:00:00Z", ai="suno")],
            SOURCES["video"][0]: [row("v", "2026-12-17T10:00:00Z")],
        })
        result = read_workspace_generation_preview(db, 101, 2)
        self.assertEqual([x["id"] for x in result["items"]], ["v", "m"])
        self.assertEqual(result["items"][1]["model"], "suno")
        self.assertEqual(set(result["items"][0]), {"id","category","model","status","origin","created_at"})

    def test_foreign_row_discards_entire_category(self):
        db = FakeDB({SOURCES["image"][0]: [
            row("mine", "2026-12-17T10:00:00Z"),
            row("foreign", "2026-12-17T11:00:00Z", owner="202"),
        ]})
        result = read_workspace_generation_preview(db, 101)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["unavailable_categories"], ["image"])
        self.assertTrue(result["partial"])

    def test_failed_category_does_not_hide_other_sources(self):
        db = FakeDB({SOURCES["voice"][0]: [row("voice", "2026-12-17T10:00:00Z")]},
                    failure=SOURCES["video"][0])
        result = read_workspace_generation_preview(db, 101)
        self.assertEqual(result["unavailable_categories"], ["video"])
        self.assertEqual(result["items"][0]["id"], "voice")
        self.assertNotIn("private database detail", str(result))

    def test_no_database_is_unavailable_not_empty_success(self):
        result = read_workspace_generation_preview(None, 101)
        self.assertEqual(result["unavailable_categories"], list(SOURCES))
        self.assertTrue(result["partial"])

    def test_invalid_identity_and_limit_rejected_before_queries(self):
        db = FakeDB()
        for uid, limit in [(0, 10), (True, 10), ("101", 10), (101, 0), (101, 21)]:
            with self.assertRaises(ValueError):
                read_workspace_generation_preview(db, uid, limit)
        self.assertEqual(db.calls, [])

    def test_bad_timestamp_or_duplicate_fails_closed(self):
        for rows in [[row("i", "bad")], [row("i", "2026-12-17T10:00:00Z")]*2]:
            result = read_workspace_generation_preview(FakeDB({SOURCES["image"][0]:rows}), 101)
            self.assertEqual(result["unavailable_categories"], ["image"])
            self.assertEqual(result["items"], [])


class GenerationCenterRenderingTests(unittest.TestCase):
    def test_partial_history_has_explicit_scope_and_unknown_status(self):
        result = read_workspace_generation_preview(FakeDB({
            SOURCES["image"][0]: [row("i", "2026-12-17T10:00:00Z", status="unmapped-status")],
        }, failure=SOURCES["video"][0]), 101)
        rendered = format_workspace_generation_preview(result)
        self.assertIn("история Workspace", rendered)
        self.assertIn("Статус не подтверждён", rendered)
        self.assertIn("Не удалось загрузить: Видео", rendered)
        self.assertNotIn("unmapped-status", rendered)
        self.assertNotIn("private database detail", rendered)

    def test_category_heading_and_empty_state_are_specific(self):
        for category, title in (("image", "Фото"), ("video", "Видео"), ("music", "Музыка"), ("voice", "Озвучка")):
            with self.subTest(category=category):
                result = {"items": [], "unavailable_categories": [], "partial": False}
                rendered = format_workspace_generation_preview(result, category_filter=category)
                self.assertIn(f"История {title.lower()} — Workspace", rendered)
                self.assertIn(f"нет записей в категории «{title}»", rendered)
                self.assertNotIn("Мои генерации — история Workspace", rendered)

    def test_exact_entry_only(self):
        self.assertTrue(is_generation_center_entry("📂 Мои генерации"))
        self.assertTrue(is_generation_center_entry("/generations"))
        self.assertFalse(is_generation_center_entry("покажи мои генерации"))
        self.assertFalse(is_generation_center_entry("/generations 202"))


class GenerationCenterHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_entry_does_not_consume_active_draft(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_is_admin", return_value=False),
            patch.object(bot, "_tg_generation_center_preview", new_callable=AsyncMock, return_value="История Workspace") as read,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "_partner_payout_handle_text_state", new_callable=AsyncMock) as payout,
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
        ):
            st = bot._ensure_state(101, 101)
            st["mode"] = "seedance_omni"
            st["seedance_omni"] = {"prompt": "keep draft"}
            before = dict(st)
            result = await bot._process_telegram_update_impl({"message": {
                "message_id": 1, "chat": {"id": 101, "type": "private"},
                "from": {"id": 101}, "text": "📂 Мои генерации",
            }})
            self.assertEqual(result, {"ok": True})
            self.assertEqual({k: v for k, v in st.items() if k != "ts"},
                             {k: v for k, v in before.items() if k != "ts"})
            self.assertGreaterEqual(st["ts"], before["ts"])
            read.assert_awaited_once_with(101)
            send.assert_awaited_once()
            payout.assert_not_awaited()
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_category_navigation_preserves_draft(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_is_admin", return_value=False),
            patch.object(bot, "_tg_generation_center_preview", new_callable=AsyncMock, return_value="История") as read,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
        ):
            st = bot._ensure_state(101, 101)
            st["mode"] = "seedance_omni"
            st["seedance_omni"] = {"prompt": "keep draft"}
            variants = [(variant, category)
                        for label, category in bot._TG_GENERATION_CATEGORY_LABELS.items()
                        for variant in (label, label.split(" ", 1)[0] + "\ufe0f " + label.split(" ", 1)[1],
                                        label.split(" ", 1)[1].upper(), "  " + label + "  ")]
            for i, (label, category) in enumerate(variants, 1):
                read.reset_mock()
                send.reset_mock()
                await bot._process_telegram_update_impl({"message": {
                    "message_id": i, "chat": {"id": 101, "type": "private"},
                    "from": {"id": 101}, "text": label,
                }})
                read.assert_awaited_with(101, category)
                self.assertEqual(st["mode"], "seedance_omni")
                self.assertEqual(st["seedance_omni"], {"prompt": "keep draft"})
                self.assertEqual(send.await_args.kwargs["reply_markup"], bot._tg_generation_category_keyboard())
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_home_button_returns_main_menu_without_generation_or_reset(self):
        import main as bot
        with (
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_is_admin", return_value=False),
            patch.object(bot, "_tg_generation_center_preview", new_callable=AsyncMock) as read,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
            patch.object(bot, "sb_clear_user_state") as clear,
        ):
            st = bot._ensure_state(101, 101)
            i = 0
            for flag in ("0", "1"):
                with patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": flag}):
                    for mode in ("chat", "seedance_omni", "gpt_image_26_t2i"):
                        for label in ("🏠 Главное меню", "🏠\ufe0f  ГЛАВНОЕ МЕНЮ"):
                            i += 1
                            st.update(mode=mode, ai_chat_mode="menu", seedance_omni={"prompt": "keep draft"})
                            send.reset_mock()
                            await bot._process_telegram_update_impl({"message": {
                                "message_id": i, "chat": {"id": 101, "type": "private"},
                                "from": {"id": 101}, "text": label,
                            }})
                            send.assert_awaited_once_with(101, "Главное меню.", reply_markup=bot._main_menu_for(101))
                            self.assertEqual(st["mode"], "chat")
                            self.assertEqual(st["seedance_omni"], {"prompt": "keep draft"})
            read.assert_not_awaited()
            charge.assert_not_called()
            enqueue.assert_not_awaited()
            clear.assert_not_called()

    async def test_group_entry_does_not_read_history(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_tg_generation_center_preview", new_callable=AsyncMock) as read,
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
        ):
            await bot._process_telegram_update_impl({"message": {
                "message_id": 1, "chat": {"id": -100, "type": "group"},
                "from": {"id": 101}, "text": "/generations",
            }})
            read.assert_not_awaited()
            self.assertIn("личном чате", send.await_args.args[1])

    async def test_preview_reads_only_authenticated_actor_and_bounds_result(self):
        import main as bot
        with (
            patch.object(bot, "_TG_GENERATION_CENTER_READS", set()),
            patch.object(bot, "sb", FakeDB()),
            patch.object(bot, "read_workspace_generation_preview", wraps=read_workspace_generation_preview) as read,
        ):
            result = await bot._tg_generation_center_preview(101)
            self.assertIn("В истории Workspace пока нет записей", result)
            read.assert_called_once_with(bot.sb, 101, 10)
            self.assertEqual(bot._TG_GENERATION_CENTER_READS, set())

    def test_menu_flag_off_and_on(self):
        import main as bot
        for enabled in ("0", "1"):
            with patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": enabled}):
                buttons = [b["text"] for row in bot._main_menu_keyboard(user_id=101)["keyboard"] for b in row]
                self.assertEqual("📂 Мои генерации" in buttons, enabled == "1")


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "disposable Redis required")
class GenerationIndexRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from urllib.parse import urlsplit
        from uuid import uuid4
        from redis.asyncio import Redis
        from app.services import telegram_generation_index as index
        url = os.environ["NABEX_TEST_REDIS_URL"]
        parsed = urlsplit(url)
        if parsed.scheme != "redis" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/15":
            self.fail("Tests require disposable loopback Redis database 15")
        self.index = index
        self.redis = Redis.from_url(url, decode_responses=True)
        self.user = int(uuid4().hex[:12], 16) + 1
        self.keys = [index.index_key(self.user, self.user), index.index_key(self.user + 1, self.user + 1)]
        patcher = patch.object(index, "get_redis", new=AsyncMock(return_value=self.redis))
        patcher.start()
        self.addCleanup(patcher.stop)

        async def cleanup():
            try:
                await self.redis.delete(*self.keys)
            finally:
                await self.redis.aclose()
        self.addAsyncCleanup(cleanup)
        self.assertTrue(await self.redis.ping())

    def job(self, model="nano-banana-3"):
        from uuid import uuid4
        job_id = str(uuid4())
        kind, provider, prefix, _ = self.index.MODELS[model]
        self.keys.append(prefix + job_id)
        return {"job_id": job_id, "generation_id": job_id, "model": model,
                "kind": kind, "provider": provider, "user_id": self.user,
                "chat_id": self.user, "prompt": "private prompt", "photo_file_ids": ["private ref"]}

    async def test_index_owner_dedupe_and_status_without_private_data(self):
        job = self.job()
        await self.index.record_confirmed_image_job(self.user, self.user, job)
        await self.index.record_confirmed_image_job(self.user, self.user, job)
        self.assertEqual(await self.redis.zcard(self.keys[0]), 1)
        self.assertGreater(await self.redis.ttl(self.keys[0]), 0)
        self.assertLessEqual(await self.redis.ttl(self.keys[0]), self.index.TTL_SECONDS)
        self.assertEqual(await self.index.read_confirmed_image_jobs(self.user+1, self.user+1), [])
        result = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertIn("не подтверждён", result[0]["status"])
        await self.redis.set(self.keys[-1], "terminal")
        result = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertIn("результат не подтверждён", result[0]["status"])
        await self.redis.set(self.keys[-1], "task:private-provider-id")
        result = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertIn("Передано провайдеру", result[0]["status"])
        for secret in ("private-provider-id", "private prompt", "private ref", job["job_id"]):
            self.assertNotIn(secret, str(result))
        self.assertNotIn("private", str(await self.redis.zrange(self.keys[0], 0, -1)))

    async def test_bound_and_stale_entries(self):
        import time
        stale = self.job()
        await self.redis.zadd(self.keys[0], {stale["model"]+":"+stale["job_id"]: time.time()-self.index.TTL_SECONDS-60})
        for _ in range(self.index.MAX_ENTRIES + 2):
            await self.index.record_confirmed_image_job(self.user, self.user, self.job())
        self.assertEqual(await self.redis.zcard(self.keys[0]), self.index.MAX_ENTRIES)
        self.assertEqual(len(await self.index.read_confirmed_image_jobs(self.user, self.user, 5)), 5)
        self.assertIsNone(await self.redis.zscore(self.keys[0], stale["model"]+":"+stale["job_id"]))

    async def test_reject_foreign_owner_and_workspace_jobs(self):
        job = self.job()
        with self.assertRaises(ValueError):
            await self.index.record_confirmed_image_job(self.user+1, self.user+1, job)
        with self.assertRaises(ValueError):
            await self.index.record_confirmed_image_job(-100, self.user, job)
        job["kind"] = "workspace_image_run"
        with self.assertRaises(ValueError):
            await self.index.record_confirmed_image_job(self.user, self.user, job)
        self.assertEqual(await self.redis.zcard(self.keys[0]), 0)

    async def test_both_model_families_use_existing_state(self):
        for model in self.index.MODELS:
            job = self.job(model)
            await self.index.record_confirmed_image_job(self.user, self.user, job)
            await self.redis.set(self.keys[-1], "failed:private")
        items = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertEqual(len(items), 3)
        self.assertTrue(all("возврат не подтверждён" in item["status"] for item in items))


    async def test_video_models_use_same_bounded_owner_index(self):
        from uuid import uuid4
        jobs = {}
        for model, (kind, worker_kind, title) in self.index.VIDEO_MODELS.items():
            job = {"job_id": uuid4().hex, "provider_kind": model,
                   "type": kind, "kind": worker_kind, "chat_id": self.user,
                   "user_id": self.user, "prompt": "private"}
            jobs[model] = job
            await self.index.record_confirmed_video_job(self.user, self.user, job)
            await self.index.record_confirmed_video_job(self.user, self.user, job)
        self.assertEqual(await self.redis.zcard(self.keys[0]), 3)
        async def state(*, queue_name, job_id):
            if job_id == jobs["happywan"]["job_id"]:
                return {"terminal": "completed", "task_id": "private-provider"}
            return {}
        with patch.object(self.index, "get_reliable_job_state", side_effect=state) as read:
            items = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertEqual(read.await_count, 2)
        by_model = {item["model"]: item["status"] for item in items}
        self.assertIn("доставка не проверена", by_model["HappyWan"])
        self.assertIn("не подтверждён", by_model["Wan 3.0"])
        self.assertIn("не подтверждён", by_model["Seedance 2.5"])
        self.assertNotIn("private", str(items))
        self.assertEqual(await self.index.read_confirmed_image_jobs(self.user+1, self.user+1), [])
        with self.assertRaises(ValueError):
            await self.index.record_confirmed_video_job(self.user+1, self.user+1, jobs["happywan"])
        with self.assertRaises(ValueError):
            await self.index.record_confirmed_video_job(-100, self.user, jobs["happywan"])

    async def test_category_filter_applies_before_limit(self):
        from uuid import uuid4
        image = self.job()
        await self.index.record_confirmed_image_job(self.user, self.user, image)
        video = {"job_id": uuid4().hex, "provider_kind": "seedance25",
                 "type": "seedance25_video", "kind": "",
                 "chat_id": self.user, "user_id": self.user}
        await self.index.record_confirmed_video_job(self.user, self.user, video)
        # Explicit ordering avoids dependence on clock resolution.
        seconds, micros = await self.redis.time()
        now = seconds + micros / 1000000
        await self.redis.zadd(self.keys[0], {
            image["model"] + ":" + image["job_id"]: now - 2,
            "seedance25:" + video["job_id"]: now - 1,
        })
        for category, title in (("image", "Nano Banana 3"), ("video", "Seedance 2.5")):
            items = await self.index.read_confirmed_image_jobs(self.user, self.user, 1, category_filter=category)
            self.assertEqual([item["model"] for item in items], [title])
        for category in ("music", "voice"):
            self.assertEqual(await self.index.read_confirmed_image_jobs(self.user, self.user, category_filter=category), [])
        with self.assertRaises(ValueError):
            await self.index.read_confirmed_image_jobs(self.user, self.user, category_filter="unknown")
        with self.assertRaises(ValueError):
            await self.index.read_confirmed_image_jobs(-100, self.user, category_filter="music")

    async def test_video_state_failure_never_claims_success(self):
        from uuid import uuid4
        job = {"job_id": uuid4().hex, "provider_kind": "happywan",
               "type": "happywan_video", "kind": "tg_happywan_video_run",
               "chat_id": self.user, "user_id": self.user}
        await self.index.record_confirmed_video_job(self.user, self.user, job)
        with patch.object(self.index, "get_reliable_job_state", new_callable=AsyncMock, side_effect=RuntimeError("secret")):
            result = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertEqual(result[0]["status"], "Статус не подтверждён")
        with patch.object(self.index, "get_reliable_job_state", new_callable=AsyncMock, return_value={"terminal": "failed"}):
            result = await self.index.read_confirmed_image_jobs(self.user, self.user)
        self.assertIn("возврат не подтверждён", result[0]["status"])


class GenerationIndexIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_index_failure_is_nonfatal_and_group_is_excluded(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": "1", "NABEX_TG_GENERATION_CENTER_INDEX": "0"}),
            patch.object(bot, "record_confirmed_image_job", new_callable=AsyncMock, side_effect=RuntimeError("test")) as write,
        ):
            await bot._tg_index_confirmed_image_job(101, 101, {"type": "private"}, {})
            write.assert_not_awaited()
            with patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER_INDEX": "1"}):
                await bot._tg_index_confirmed_image_job(-100, 101, {"type": "group"}, {})
                write.assert_not_awaited()
                await bot._tg_index_confirmed_image_job(101, 101, {"type": "private"}, {})
                write.assert_awaited_once()


    async def test_video_index_is_gated_and_nonfatal(self):
        import main as bot
        with (
            patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER": "1", "NABEX_TG_GENERATION_CENTER_INDEX": "0"}),
            patch.object(bot, "record_confirmed_video_job", new_callable=AsyncMock, side_effect=RuntimeError("test")) as write,
        ):
            await bot._tg_index_confirmed_video_job(101, 101, {})
            write.assert_not_awaited()
            with patch.dict(os.environ, {"NABEX_TG_GENERATION_CENTER_INDEX": "1"}):
                await bot._tg_index_confirmed_video_job(-100, 101, {})
                write.assert_not_awaited()
                await bot._tg_index_confirmed_video_job(101, 101, {})
                write.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
