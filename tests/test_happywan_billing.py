import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import happywan_billing as billing

REQUEST = "bc774c91-42bd-48f2-a4ef-8558d7e936cb"
PAYLOAD = {"model": "happywan/video", "resolution": "720P", "duration": 10, "prompt": "test"}


class Query:
    def __init__(self, db):
        self.db = db
        self.filters = {}
        self.update_data = None
    def select(self, *_): return self
    def eq(self, key, value): self.filters[key] = value; return self
    def limit(self, *_): return self
    def contains(self, key, value): self.filters[key] = value; return self
    def order(self, *_args, **_kwargs): return self
    def gt(self, key, value): self.filters[key] = ("gt", value); return self
    def update(self, value): self.update_data = value; return self
    def execute(self):
        if self.db.read_error:
            raise RuntimeError("offline")
        if self.update_data is not None:
            for rows in self.db.ledger.values():
                for row in rows:
                    if row.get("id") == self.filters.get("id"):
                        row.update(self.update_data)
            return SimpleNamespace(data=[])
        if self.filters.get("telegram_user_id") is not None:
            key = (self.filters.get("telegram_user_id"), self.filters.get("reason"), self.filters.get("ref_id"))
            rows = list(self.db.ledger.get(key, []))
        else:
            rows = [row for group in self.db.ledger.values() for row in group]
            rows = [row for row in rows
                    if row.get("reason") == self.filters.get("reason")
                    and row.get("ref_id") == self.filters.get("ref_id")]
        if "meta" in self.filters:
            rows = [r for r in rows if all((r.get("meta") or {}).get(k) == v for k, v in self.filters["meta"].items())]
        return SimpleNamespace(data=rows[:2])


class FakeDB:
    def __init__(self):
        self.ledger = {}
        self.balance = {42: 100}
        self.calls = []
        self.failure = None
        self.commit = True
        self.read_error = False
        self.next_id = 0
    def table(self, name):
        assert name == "bot_balance_ledger"
        return Query(self)
    def rpc(self, name, args):
        self.calls.append((name, args))
        def execute():
            user = args["p_telegram_user_id"]
            reason = args["p_reason"]
            ref = args["p_ref_id"]
            key = (user, reason, ref)
            if name == billing.HAPPYWAN_CHARGE_RPC:
                old = self.ledger.get(key, [])
                if old:
                    row = old[0]
                    old_meta = row["meta"]
                    new_meta = args["p_meta"]
                    if (row["delta_tokens"] != -args["p_amount"]
                        or any(old_meta.get(k) != new_meta.get(k) for k in
                               ("request_fingerprint", "resolution", "provider", "model", "origin"))):
                        raise RuntimeError("WAN3_IDEMPOTENCY_CONFLICT")
                    result = {"ok": True, "charged": False, "already_charged": True,
                              "ledger_id": row["id"], "balance_tokens": self.balance[user]}
                elif self.commit:
                    if self.balance[user] < args["p_amount"]:
                        prefix = "HAPPYWAN" if reason == billing.HAPPYWAN_CHARGE_REASON else "WAN3"
                        raise RuntimeError(f"{prefix}_INSUFFICIENT_BALANCE:{self.balance[user]}:{args['p_amount']}")
                    self.balance[user] -= args["p_amount"]
                    self.next_id += 1
                    self.ledger[key] = [{"id": str(self.next_id), "telegram_user_id": user,
                        "delta_tokens": -args["p_amount"], "reason": reason, "ref_id": ref, "meta": args["p_meta"]}]
                    result = {"ok": True, "charged": True, "already_charged": False,
                              "ledger_id": str(self.next_id), "balance_tokens": self.balance[user]}
                else:
                    result = {"ok": True, "charged": False}
            elif name == billing.HAPPYWAN_REFUND_RPC:
                old = self.ledger.get(key, [])
                if old:
                    result = False
                elif self.commit:
                    self.balance[user] += args["p_amount"]
                    self.next_id += 1
                    self.ledger[key] = [{"id": str(self.next_id), "telegram_user_id": user,
                        "delta_tokens": args["p_amount"], "reason": reason, "ref_id": ref, "meta": args["p_meta"]}]
                    result = True
                else:
                    result = False
            else:
                raise AssertionError(name)
            if self.failure:
                raise self.failure
            return SimpleNamespace(data=result)
        return SimpleNamespace(execute=execute)


class HappyWanBillingTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.charge = billing.prepare_happywan_charge(42, REQUEST, 20, PAYLOAD, origin="workspace_video")
        self.patcher_db = patch.object(billing, "supabase", self.db)
        self.patcher_user = patch.object(billing, "resolve_billing_user_id", side_effect=lambda x: x)
        self.patcher_ref = patch.object(billing, "ledger_ref_exists", side_effect=lambda **kw: (
            (42, kw["reason"], kw["ref_id"]) in self.db.ledger
        ))
        self.patcher_db.start(); self.patcher_user.start(); self.patcher_ref.start()
        self.addCleanup(self.patcher_db.stop); self.addCleanup(self.patcher_user.stop); self.addCleanup(self.patcher_ref.stop)

    def test_an_existing_workspace_debit_cannot_authorize_another_job(self):
        self.assertEqual(billing.charge_happywan_once(self.charge, meta={"happywan_job_id": "original"}),
                         self.charge["ref_id"])
        with self.assertRaises(billing.HappyWanBillingConflict):
            billing.charge_happywan_once(self.charge, meta={"happywan_job_id": "duplicate"})
        self.assertEqual(len(self.db.calls), 1)
        self.assertEqual(self.db.balance[42], 80)

    def test_workspace_charge_duration_reads_original_debit_without_creating_a_charge(self):
        self.assertIsNone(billing.get_happywan_workspace_charge_duration(42, REQUEST))
        for duration in (-1, 45):
            with self.subTest(duration=duration):
                request = str(uuid.uuid4())
                charge = billing.prepare_happywan_charge(42, request, 20, dict(PAYLOAD, duration=duration),
                                                         origin="workspace_video")
                billing.charge_happywan_once(charge, meta={"duration": duration})
                before = len(self.db.calls)
                self.assertEqual(billing.get_happywan_workspace_charge_duration(42, request), duration)
                self.assertIsNone(billing.get_happywan_workspace_charge_duration(43, request))
                self.assertEqual(len(self.db.calls), before)

    def test_request_identity_and_origin_are_scoped(self):
        same = billing.prepare_happywan_charge(42, REQUEST, 20, dict(reversed(list(PAYLOAD.items()))), origin="workspace_video")
        self.assertEqual(self.charge, same)
        self.assertNotEqual(self.charge["ref_id"], billing.prepare_happywan_charge(42, REQUEST, 20, PAYLOAD, origin="telegram_video")["ref_id"])
        self.assertNotEqual(self.charge["ref_id"], billing.prepare_happywan_charge(43, REQUEST, 20, PAYLOAD, origin="workspace_video")["ref_id"])

    def test_invalid_tariff_identity_and_payload_fail_closed(self):
        for amount in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                billing.prepare_happywan_charge(42, REQUEST, amount, PAYLOAD, origin="workspace_video")
        with self.assertRaises(ValueError):
            billing.prepare_happywan_charge(42, "not-uuid", 2, PAYLOAD, origin="workspace_video")
        normalized = billing.prepare_happywan_charge(42, REQUEST, 2, {**PAYLOAD, "resolution": "720p"}, origin="workspace_video")
        self.assertEqual(normalized["resolution"], "720P")
        with self.assertRaises(ValueError):
            billing.prepare_happywan_charge(42, REQUEST, 2, {**PAYLOAD, "resolution": "4K"}, origin="workspace_video")
        with self.assertRaises(ValueError):
            billing.prepare_happywan_charge(42, REQUEST, 2, PAYLOAD, origin="production")

    def test_one_atomic_debit_for_retries(self):
        self.assertEqual(billing.charge_happywan_once(self.charge), self.charge["ref_id"])
        self.assertEqual(billing.charge_happywan_once(self.charge), self.charge["ref_id"])
        self.assertEqual(self.db.balance[42], 80)
        self.assertEqual(len([x for x in self.db.calls if x[0] == billing.HAPPYWAN_CHARGE_RPC]), 1)

    def test_changed_request_conflicts_without_second_debit(self):
        billing.charge_happywan_once(self.charge)
        altered = billing.prepare_happywan_charge(42, REQUEST, 21, PAYLOAD, origin="workspace_video")
        with self.assertRaises(billing.HappyWanBillingConflict):
            billing.charge_happywan_once(altered)
        self.assertEqual(self.db.balance[42], 80)

    def test_lost_charge_response_is_verified_from_ledger(self):
        self.db.failure = TimeoutError("response lost after commit")
        self.assertEqual(billing.charge_happywan_once(self.charge), self.charge["ref_id"])
        self.assertEqual(self.db.balance[42], 80)

    def test_ambiguous_charge_without_ledger_does_not_fallback(self):
        self.db.commit = False
        self.db.failure = TimeoutError("unknown")
        with self.assertRaises(billing.HappyWanBillingUnconfirmed):
            billing.charge_happywan_once(self.charge)
        self.assertEqual(self.db.balance[42], 100)

    def test_insufficient_balance_is_reported(self):
        self.db.balance[42] = 2
        with self.assertRaises(billing.HappyWanInsufficientBalance):
            billing.charge_happywan_once(self.charge)
        self.assertEqual(self.db.balance[42], 2)

    def test_refund_requires_verified_original_charge_and_is_idempotent(self):
        with self.assertRaises(billing.HappyWanBillingUnconfirmed):
            billing.refund_happywan_once(self.charge)
        billing.charge_happywan_once(self.charge)
        self.assertTrue(billing.refund_happywan_once(self.charge))
        self.assertFalse(billing.refund_happywan_once(self.charge))
        self.assertEqual(self.db.balance[42], 100)
        self.assertEqual(len([x for x in self.db.calls if x[0] == billing.HAPPYWAN_REFUND_RPC]), 1)

    def test_lost_refund_response_is_verified_from_ledger(self):
        billing.charge_happywan_once(self.charge)
        self.db.failure = TimeoutError("refund committed but response lost")
        self.assertTrue(billing.refund_happywan_once(self.charge))
        self.assertEqual(self.db.balance[42], 100)

    def test_refund_rejects_mismatched_fingerprint(self):
        billing.charge_happywan_once(self.charge)
        changed = billing.prepare_happywan_charge(42, REQUEST, 20, {**PAYLOAD, "prompt": "different"}, origin="workspace_video")
        with self.assertRaises(billing.HappyWanBillingConflict):
            billing.refund_happywan_once(changed)
        self.assertEqual(self.db.balance[42], 80)

    def test_provider_submission_marker_is_one_shot(self):
        billing.charge_happywan_once(self.charge)
        self.assertTrue(billing.mark_happywan_submission_started(self.charge["ref_id"], job_id="job-1"))
        self.assertFalse(billing.mark_happywan_submission_started(self.charge["ref_id"], job_id="job-1"))
        self.assertTrue(billing.is_happywan_provider_submission_started(self.charge["ref_id"]))

    def test_worker_charge_lookup_is_exact(self):
        self.assertIsNone(billing.get_happywan_charge_amount(42, ref_id=self.charge["ref_id"]))
        billing.charge_happywan_once(self.charge)
        self.assertEqual(billing.get_happywan_charge_amount(42, ref_id=self.charge["ref_id"]), 20)

    def test_task_id_is_durable_in_charge_metadata(self):
        billing.charge_happywan_once(self.charge, meta={"happywan_job_id": "job-1"})
        self.assertTrue(billing.persist_happywan_task_id(self.charge["ref_id"], "task-1", "job-1"))
        self.assertEqual(billing.load_happywan_task_id(self.charge["ref_id"]), "task-1")

    def test_refunded_request_cannot_be_charged_again(self):
        billing.charge_happywan_once(self.charge)
        billing.refund_happywan_once(self.charge)
        with self.assertRaises(billing.HappyWanBillingConflict):
            billing.charge_happywan_once(self.charge)
        self.assertEqual(self.db.balance[42], 100)


if __name__ == "__main__":
    unittest.main()
