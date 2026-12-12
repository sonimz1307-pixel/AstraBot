import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from nano_banana_3_billing import (
    BillingConflict, BillingUnconfirmed, InsufficientBalance,
    CHARGE_REASON, REFUND_REASON, CHARGE_RPC, REFUND_RPC,
    prepare_charge, charge_once, refund_once,
)

REQUEST = "bc774c91-42bd-48f2-a4ef-8558d7e936cb"


class FakeDB:
    def __init__(self):
        self.ledger = {}
        self.calls = []
        self.failure = None
        self.commit = True
        self.read_error = False

    def table(self, name):
        assert name == "bot_balance_ledger"
        query = MagicMock()
        filters = {}
        query.select.return_value = query
        query.limit.return_value = query
        def eq(k, v):
            filters[k] = v
            return query
        query.eq.side_effect = eq
        def execute():
            if self.read_error:
                raise RuntimeError("offline")
            key = tuple(filters[k] for k in ("telegram_user_id", "reason", "ref_id"))
            return SimpleNamespace(data=self.ledger.get(key, []))
        query.execute.side_effect = execute
        return query

    def rpc(self, name, args):
        self.calls.append((name, args))
        def execute():
            key = (args["p_telegram_user_id"], args["p_reason"], args["p_ref_id"])
            if name == REFUND_RPC:
                inserted = self.commit and key not in self.ledger
                if inserted:
                    self.ledger[key] = [{"delta_tokens": args["p_amount"], "meta": args["p_meta"]}]
                if self.failure:
                    raise self.failure
                return SimpleNamespace(data=bool(inserted))
            if self.commit and key not in self.ledger:
                self.ledger[key] = [{"delta_tokens": -args["p_amount"], "meta": args["p_meta"]}]
            if self.failure:
                raise self.failure
            return SimpleNamespace(data={"ok": True})
        return SimpleNamespace(execute=execute)


class BillingTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.contract = patch("nano_banana_3_billing.CHARGE_RPC_CONTRACT_VERIFIED", True)
        self.contract.start()
        self.addCleanup(self.contract.stop)
        self.db = FakeDB()
        self.charge = prepare_charge(42, REQUEST, 5, {"resolution": "4K", "prompt": "test"})

    def test_unverified_rpc_contract_fails_closed(self):
        from unittest.mock import patch
        with patch("nano_banana_3_billing.CHARGE_RPC_CONTRACT_VERIFIED", False):
            with self.assertRaises(BillingUnconfirmed):
                charge_once(self.db, self.charge)
        self.assertEqual(self.db.calls, [])

    def test_stable_request_and_account_scope(self):
        self.assertEqual(self.charge, prepare_charge(42, REQUEST, 5, {"prompt": "test", "resolution": "4K"}))
        self.assertNotEqual(self.charge.ref_id, prepare_charge(43, REQUEST, 5, {}).ref_id)

    def test_invalid_tariffs_and_id(self):
        for amount in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                prepare_charge(42, REQUEST, amount, {})
        with self.assertRaises(ValueError):
            prepare_charge(42, "not-a-uuid", 5, {})

    def test_repeat_only_one_debit(self):
        self.assertEqual(charge_once(self.db, self.charge), self.charge.ref_id)
        self.assertEqual(charge_once(self.db, self.charge), self.charge.ref_id)
        self.assertEqual(len(self.db.calls), 1)
        name, args = self.db.calls[0]
        self.assertEqual(name, CHARGE_RPC)
        self.assertEqual(args["p_reason"], CHARGE_REASON)
        self.assertEqual(args["p_amount"], 5)

    def test_different_payload_or_price_conflict(self):
        charge_once(self.db, self.charge)
        for altered in (prepare_charge(42, REQUEST, 6, {"resolution": "4K", "prompt": "test"}),
                        prepare_charge(42, REQUEST, 5, {"resolution": "4K", "prompt": "other"})):
            with self.assertRaises(BillingConflict):
                charge_once(self.db, altered)
        self.assertEqual(len(self.db.calls), 1)

    def test_lost_rpc_response_after_commit(self):
        self.db.failure = TimeoutError("lost response")
        self.assertEqual(charge_once(self.db, self.charge), self.charge.ref_id)
        self.assertEqual(charge_once(self.db, self.charge), self.charge.ref_id)
        self.assertEqual(len(self.db.calls), 1)

    def test_ambiguous_without_commit_no_fallback(self):
        self.db.commit = False
        self.db.failure = TimeoutError("unknown")
        with self.assertRaises(BillingUnconfirmed):
            charge_once(self.db, self.charge)
        self.assertEqual(len(self.db.calls), 1)

    def test_rpc_success_without_ledger_fails_closed(self):
        self.db.commit = False
        with self.assertRaises(BillingUnconfirmed):
            charge_once(self.db, self.charge)

    def test_insufficient_balance(self):
        self.db.commit = False
        self.db.failure = RuntimeError("WAN3_INSUFFICIENT_BALANCE: 2: 5")
        with self.assertRaises(InsufficientBalance):
            charge_once(self.db, self.charge)

    def test_refunded_request_cannot_be_charged_again(self):
        charge_once(self.db, self.charge)
        self.db.ledger[(42, REFUND_REASON, self.charge.ref_id)] = [{"delta_tokens": 5}]
        with self.assertRaises(BillingConflict):
            charge_once(self.db, self.charge)
        self.assertEqual(len(self.db.calls), 1)

    def test_unavailable_ledger_prevents_debit(self):
        self.db.read_error = True
        with self.assertRaises(BillingUnconfirmed):
            charge_once(self.db, self.charge)
        self.assertEqual(self.db.calls, [])

    def test_duplicate_ledger_rejected(self):
        charge_once(self.db, self.charge)
        rows = self.db.ledger[(42, CHARGE_REASON, self.charge.ref_id)]
        rows.append(dict(rows[0]))
        with self.assertRaises(BillingUnconfirmed):
            charge_once(self.db, self.charge)
        self.assertEqual(len(self.db.calls), 1)


    def test_refund_requires_a_verified_original_debit(self):
        with self.assertRaises(BillingUnconfirmed):
            refund_once(self.db, self.charge)
        self.assertEqual(self.db.calls, [])

    def test_refund_is_atomic_and_idempotent(self):
        charge_once(self.db, self.charge)
        self.assertTrue(refund_once(self.db, self.charge, meta={"stage": "confirmed_provider_failure"}))
        self.assertFalse(refund_once(self.db, self.charge))
        calls = [item for item in self.db.calls if item[0] == REFUND_RPC]
        self.assertEqual(len(calls), 1)
        name, args = calls[0]
        self.assertEqual(name, REFUND_RPC)
        self.assertEqual(args["p_telegram_user_id"], self.charge.user_id)
        self.assertEqual(args["p_amount"], self.charge.amount)
        self.assertEqual(args["p_reason"], REFUND_REASON)
        self.assertEqual(args["p_ref_id"], self.charge.ref_id)
        import uuid
        self.assertEqual(args["p_ledger_id"], str(uuid.uuid5(uuid.UUID(self.charge.ref_id), "refund")))

    def test_refund_rejects_mismatched_charge_amount_or_fingerprint(self):
        charge_once(self.db, self.charge)
        altered = prepare_charge(42, REQUEST, 6, {"resolution": "4K", "prompt": "test"})
        with self.assertRaises(BillingConflict):
            refund_once(self.db, altered)
        altered_payload = prepare_charge(42, REQUEST, 5, {"resolution": "4K", "prompt": "different"})
        with self.assertRaises(BillingConflict):
            refund_once(self.db, altered_payload)
        self.assertEqual(len([x for x in self.db.calls if x[0] == REFUND_RPC]), 0)

    def test_ambiguous_refund_response_after_commit_is_verified_from_ledger(self):
        charge_once(self.db, self.charge)
        self.db.failure = TimeoutError("lost refund response")
        self.assertTrue(refund_once(self.db, self.charge))
        self.assertFalse(refund_once(self.db, self.charge))
        self.assertEqual(len([x for x in self.db.calls if x[0] == REFUND_RPC]), 1)

    def test_malformed_existing_refund_is_rejected(self):
        charge_once(self.db, self.charge)
        self.db.ledger[(42, REFUND_REASON, self.charge.ref_id)] = [{
            "delta_tokens": self.charge.amount + 1,
            "meta": {"request_fingerprint": self.charge.fingerprint, "provider": "kie",
                     "model": self.charge.model, "resolution": self.charge.resolution,
                     "origin": "workspace_image"},
        }]
        with self.assertRaises(BillingConflict):
            refund_once(self.db, self.charge)
        self.assertEqual(len([x for x in self.db.calls if x[0] == REFUND_RPC]), 0)

    def test_worker_verification_is_read_only(self):
        from nano_banana_3_billing import verify_existing_charge
        with self.assertRaises(BillingUnconfirmed):
            verify_existing_charge(self.db,self.charge)
        self.assertFalse(self.db.calls)
        charge_once(self.db,self.charge)
        verify_existing_charge(self.db,self.charge)
        self.db.ledger[(42, REFUND_REASON, self.charge.ref_id)] = [{"delta_tokens":5}]
        with self.assertRaises(BillingConflict):
            verify_existing_charge(self.db,self.charge)
        self.assertEqual(len(self.db.calls),1)
