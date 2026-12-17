import unittest
from types import SimpleNamespace
from app.services.telegram_generation_center import read_workspace_generation_preview, SOURCES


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


if __name__ == "__main__":
    unittest.main()
