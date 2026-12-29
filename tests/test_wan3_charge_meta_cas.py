import unittest
from unittest.mock import patch

import wan3_billing


class _Response:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db):
        self.db = db
        self.filters = {}
        self.update_values = None
        self.selected = None

    def select(self, fields):
        self.selected = fields
        return self

    def update(self, values):
        self.update_values = values
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def is_(self, key, value):
        self.filters[key] = None if value == "null" else value
        return self

    def filter(self, key, operator, value):
        import json
        if operator != "eq":
            raise AssertionError("unexpected filter operator")
        self.filters[key] = json.loads(value)
        return self

    def limit(self, _count):
        return self

    def execute(self):
        if self.update_values is None:
            row = dict(self.db.row)
            if self.filters.get("reason") != row["reason"] or self.filters.get("ref_id") != row["ref_id"]:
                return _Response([])
            return _Response([row])

        if self.filters.get("id") != self.db.row["id"]:
            return _Response([])
        if "meta" not in self.filters or self.filters["meta"] != self.db.row.get("meta"):
            return _Response([])
        if self.db.force_one_conflict:
            self.db.force_one_conflict = False
            self.db.row["meta"] = {**(self.db.row.get("meta") or {}), "provider_task_id": "kie-existing"}
            return _Response([])
        self.db.row["meta"] = dict(self.update_values["meta"])
        return _Response([{"id": self.db.row["id"]}])


class _FakeDB:
    def __init__(self, meta, force_one_conflict=False):
        self.row = {
            "id": "ledger-source-1",
            "reason": "kling3_kie_create",
            "ref_id": "12345678-1234-4234-8234-123456789abc",
            "meta": meta,
        }
        self.force_one_conflict = force_one_conflict

    def table(self, _name):
        return _Query(self)


class Wan3ChargeMetaCasTests(unittest.TestCase):
    def test_concurrent_metadata_update_is_retried_without_lost_fields(self):
        fake = _FakeDB({"wan3_recovery_open": True}, force_one_conflict=True)
        with patch.object(wan3_billing, "supabase", fake):
            ok = wan3_billing.patch_wan3_charge_meta(
                fake.row["ref_id"],
                {"kling3_provider_submission_started": True},
                charge_reason="kling3_kie_create",
            )
        self.assertTrue(ok)
        self.assertEqual(fake.row["meta"]["provider_task_id"], "kie-existing")
        self.assertTrue(fake.row["meta"]["kling3_provider_submission_started"])

    def test_null_metadata_uses_null_compare_and_swap(self):
        fake = _FakeDB(None)
        with patch.object(wan3_billing, "supabase", fake):
            ok = wan3_billing.patch_wan3_charge_meta(
                fake.row["ref_id"], {"wan3_recovery_open": True},
                charge_reason="kling3_kie_create",
            )
        self.assertTrue(ok)
        self.assertTrue(fake.row["meta"]["wan3_recovery_open"])


if __name__ == "__main__":
    unittest.main()