import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import os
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


if __name__ == "__main__":
    unittest.main()
