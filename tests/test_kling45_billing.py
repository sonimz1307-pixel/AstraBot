from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import kling45_billing
from seedance25_billing import REFUND_SOURCE_REASON_BY_REFUND_REASON


class Kling45BillingTests(unittest.TestCase):
    def _client_with_ledger(self, rows):
        response = MagicMock()
        response.execute.return_value.data = {
            "ok": True, "charged": True, "already_charged": False,
            "ledger_id": "rpc-ledger", "balance_tokens": 80, "telegram_user_id": 7,
        }
        ledger_response = MagicMock()
        ledger_response.execute.return_value.data = rows
        client = MagicMock()
        client.rpc.return_value = response
        client.table.return_value.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value = ledger_response
        return client

    def test_charge_requires_exact_ledger_debit_after_atomic_rpc(self):
        ref = "00000000-0000-0000-0000-000000000123"
        row = {
            "id": "ledger-verified", "telegram_user_id": 7, "delta_tokens": -20,
            "reason": "kling45_video", "ref_id": ref, "meta": {"provider_kind": "kling45"},
        }
        client = self._client_with_ledger([row])
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7):
            result = kling45_billing.charge_kling45_once(7, 20, ref_id=ref, meta={"provider_kind": "wrong-provider"})
        self.assertTrue(result["charged"])
        self.assertEqual(result["ledger_id"], "ledger-verified")
        args = client.rpc.call_args.args
        self.assertEqual(args[0], "nabex_wan3_charge_once")
        self.assertEqual(args[1]["p_reason"], "kling45_video")
        self.assertEqual(args[1]["p_ref_id"], ref)
        self.assertEqual(args[1]["p_meta"]["provider_kind"], "kling45")

    def test_charge_fails_closed_when_rpc_success_has_no_matching_ledger_debit(self):
        ref = "00000000-0000-0000-0000-000000000123"
        client = self._client_with_ledger([])
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7):
            with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                kling45_billing.charge_kling45_once(7, 20, ref_id=ref, attempts=1)

    def test_charge_rejects_mismatched_user_amount_or_provider_metadata(self):
        ref = "00000000-0000-0000-0000-000000000123"
        row = {
            "id": "ledger-verified", "telegram_user_id": 8, "delta_tokens": -20,
            "reason": "kling45_video", "ref_id": ref, "meta": {"provider_kind": "kling45"},
        }
        client = self._client_with_ledger([row])
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7):
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                kling45_billing.charge_kling45_once(7, 20, ref_id=ref, attempts=1)

    def test_charge_reason_allowlist_rejection_fails_without_retry(self):
        ref = "00000000-0000-0000-0000-000000000123"
        client = MagicMock()
        client.rpc.side_effect = RuntimeError("WAN3_INVALID_REASON:kling45_video")
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7):
            with self.assertRaisesRegex(RuntimeError, "not enabled"):
                kling45_billing.charge_kling45_once(7, 20, ref_id=ref, attempts=3)
        client.rpc.assert_called_once()

    def test_refund_reason_is_bound_to_exact_kling45_source_debit(self):
        self.assertEqual(REFUND_SOURCE_REASON_BY_REFUND_REASON["kling45_video_refund"], "kling45_video")

    def test_charge_rejects_non_uuid_reference_before_database_call(self):
        client = MagicMock()
        with patch.object(kling45_billing, "supabase", client):
            with self.assertRaises(ValueError):
                kling45_billing.charge_kling45_once(7, 20, ref_id="not-a-uuid")
        client.rpc.assert_not_called()

    def test_refund_delegates_to_exact_source_reason_guard(self):
        with patch.object(kling45_billing, "refund_seedance25_once", return_value=True) as refund:
            self.assertTrue(kling45_billing.refund_kling45_once(
                7, 20, ref_id="00000000-0000-0000-0000-000000000123",
            ))
        self.assertEqual(refund.call_args.kwargs["reason"], "kling45_video_refund")

    def test_refund_idempotent_replay_is_confirmed_after_source_guard_verification(self):
        with patch.object(kling45_billing, "refund_seedance25_once", return_value=False) as refund:
            self.assertTrue(kling45_billing.refund_kling45_once(
                7, 20, ref_id="00000000-0000-0000-0000-000000000123",
            ))
        refund.assert_called_once()

    def test_refund_rejects_non_positive_amount(self):
        with patch.object(kling45_billing, "refund_seedance25_once") as refund:
            with self.assertRaisesRegex(ValueError, "must be positive"):
                kling45_billing.refund_kling45_once(
                    7, 0, ref_id="00000000-0000-0000-0000-000000000123",
                )
        refund.assert_not_called()

    def test_refund_metadata_does_not_invent_provider_field(self):
        with patch.object(kling45_billing, "refund_seedance25_once", return_value=True) as refund:
            kling45_billing.refund_kling45_once(
                7, 20, ref_id="00000000-0000-0000-0000-000000000123",
                meta={"stage": "provider_terminal_fail", "provider_kind": "wrong-provider"},
            )
        self.assertNotIn("provider", refund.call_args.kwargs["meta"])
        self.assertEqual(refund.call_args.kwargs["meta"]["provider_kind"], "kling45")
        self.assertEqual(refund.call_args.kwargs["meta"]["stage"], "provider_terminal_fail")

    def test_task_id_lookup_rejects_ambiguous_source_rows(self):
        response = MagicMock()
        response.execute.return_value.data = [{"meta": {}}, {"meta": {}}]
        client = MagicMock()
        client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value = response
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7):
            with self.assertRaises(RuntimeError):
                kling45_billing.load_kling45_task_id(7, "00000000-0000-0000-0000-000000000123")


    def test_task_id_persistence_is_bound_to_canonical_user_and_exact_debit(self):
        ref = "00000000-0000-0000-0000-000000000123"
        row = {
            "id": "ledger-verified",
            "meta": {"provider_kind": "kling45"},
        }
        client = MagicMock()
        update_response = MagicMock()
        update_response.execute.return_value.data = [{"id": "ledger-verified"}]
        client.table.return_value.update.return_value.eq.return_value.eq.return_value = update_response
        with patch.object(kling45_billing, "supabase", client), \
             patch.object(kling45_billing, "resolve_billing_user_id", return_value=7), \
             patch.object(kling45_billing, "_get_kling45_task_row", return_value=row) as lookup:
            self.assertTrue(kling45_billing.persist_kling45_task_id(7, ref, "provider-task"))
        lookup.assert_called_once_with(7, ref)
        client.table.return_value.update.assert_called_once_with({
            "meta": {
                "provider_kind": "kling45",
                "provider_task_id": "provider-task",
                "kling45_task_id_saved": True,
            }
        })

    def test_task_id_lookup_requires_canonical_user_and_returns_only_verified_row(self):
        ref = "00000000-0000-0000-0000-000000000123"
        row = {"meta": {"provider_task_id": "provider-task"}}
        with patch.object(kling45_billing, "_get_kling45_task_row", return_value=row) as lookup:
            self.assertEqual(kling45_billing.load_kling45_task_id(7, ref), "provider-task")
        lookup.assert_called_once_with(7, ref)

    def test_task_id_persistence_refuses_missing_source_debit(self):
        ref = "00000000-0000-0000-0000-000000000123"
        with patch.object(kling45_billing, "supabase", MagicMock()), \
             patch.object(kling45_billing, "_get_kling45_task_row", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "source debit is missing"):
                kling45_billing.persist_kling45_task_id(7, ref, "provider-task")



if __name__ == "__main__":
    unittest.main()
