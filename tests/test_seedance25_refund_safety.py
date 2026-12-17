"""Workspace Seedance 2.5 refund confirmation tests; no Supabase calls are made."""
import unittest
from unittest.mock import patch

import seedance25_billing
from app.routers import web_workspace_api


class Seedance25WorkspaceRefundSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_rpc_success_confirms_refund_without_ledger_fallback(self):
        ref_id = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"
        meta = {"origin": "workspace_video", "stage": "route"}

        with (
            patch.object(web_workspace_api, "refund_seedance25_once", return_value=True) as refund,
            patch.object(web_workspace_api, "ledger_ref_exists") as ledger_check,
            patch.object(web_workspace_api, "add_tokens") as legacy_refund,
        ):
            await web_workspace_api._workspace_seedance25_refund_confirmed(
                user_id=123, tokens=17, reason="seedance25_video_refund",
                ref_id=ref_id, meta=meta,
            )

        refund.assert_called_once_with(
            123, 17, reason="seedance25_video_refund", ref_id=ref_id, meta=meta
        )
        ledger_check.assert_not_called()
        legacy_refund.assert_not_called()

    async def test_existing_verified_refund_ledger_confirms_idempotent_replay(self):
        ref_id = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"

        with (
            patch.object(web_workspace_api, "refund_seedance25_once", return_value=False),
            patch.object(web_workspace_api, "ledger_ref_exists") as ledger_check,
        ):
            await web_workspace_api._workspace_seedance25_refund_confirmed(
                user_id=123, tokens=17, reason="seedance25_video_refund",
                ref_id=ref_id, meta={"stage": "retry"},
            )

        ledger_check.assert_not_called()

    async def test_unconfirmed_refund_fails_closed(self):
        ref_id = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"

        with (
            patch.object(
                web_workspace_api, "refund_seedance25_once",
                side_effect=RuntimeError("refund ledger was not confirmed"),
            ),
            patch.object(web_workspace_api, "ledger_ref_exists") as ledger_check,
            patch.object(web_workspace_api, "add_tokens") as legacy_refund,
        ):
            with self.assertRaisesRegex(RuntimeError, "refund ledger was not confirmed"):
                await web_workspace_api._workspace_seedance25_refund_confirmed(
                    user_id=123, tokens=17, reason="seedance25_video_refund",
                    ref_id=ref_id, meta={"stage": "route"},
                )

        ledger_check.assert_not_called()
        legacy_refund.assert_not_called()

    async def test_rpc_error_is_not_converted_into_success(self):
        with (
            patch.object(
                web_workspace_api, "refund_seedance25_once",
                side_effect=RuntimeError("refund RPC unavailable"),
            ),
            patch.object(web_workspace_api, "ledger_ref_exists") as ledger_check,
        ):
            with self.assertRaisesRegex(RuntimeError, "refund RPC unavailable"):
                await web_workspace_api._workspace_seedance25_refund_confirmed(
                    user_id=123, tokens=17, reason="seedance25_video_refund",
                    ref_id="4ac7662c-0ad8-4a63-a5d4-c055bb9d236a",
                    meta={"stage": "route"},
                )

        ledger_check.assert_not_called()



class WorkspaceVideoRefundReasonTests(unittest.TestCase):
    def test_seedance_and_wan_use_one_canonical_refund_reason(self):
        self.assertEqual(
            web_workspace_api._canonical_workspace_video_refund_reason(
                "seedance25", "workspace_video_refund"
            ),
            "seedance25_video_refund",
        )
        self.assertEqual(
            web_workspace_api._canonical_workspace_video_refund_reason(
                "wan3", "workspace_video_refund"
            ),
            "wan3_video_refund",
        )

    def test_other_video_providers_keep_their_existing_refund_reason(self):
        self.assertEqual(
            web_workspace_api._canonical_workspace_video_refund_reason(
                "kling", "kling3_kie_refund"
            ),
            "kling3_kie_refund",
        )
        self.assertEqual(
            web_workspace_api._canonical_workspace_video_refund_reason(
                "kling", ""
            ),
            "workspace_video_refund",
        )


class _RefundLedgerQuery:
    def __init__(self, db):
        self.db = db
        self.filters = {}
        self.max_rows = 10

    def select(self, _columns):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def limit(self, value):
        self.max_rows = value
        return self

    def execute(self):
        self.db.lookup_filters.append(dict(self.filters))
        rows = [
            row for row in self.db.ledger_rows
            if all(row.get(key) == value for key, value in self.filters.items())
        ]
        return type("Response", (), {"data": rows[:self.max_rows]})()


class _RefundRpc:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return type("Response", (), {"data": self.result})()


class _RefundBillingDb:
    def __init__(self, ledger_rows, rpc_result=True, write_refund_on_success=True):
        self.ledger_rows = list(ledger_rows)
        self.rpc_result = rpc_result
        self.write_refund_on_success = write_refund_on_success
        self.lookup_filters = []
        self.rpc_calls = []

    def table(self, name):
        if name != "bot_balance_ledger":
            raise AssertionError(f"Unexpected table: {name}")
        return _RefundLedgerQuery(self)

    def rpc(self, name, args):
        self.rpc_calls.append((name, dict(args)))
        if self.rpc_result and self.write_refund_on_success:
            self.ledger_rows.append({
                "id": args["p_ledger_id"],
                "telegram_user_id": args["p_telegram_user_id"],
                "delta_tokens": args["p_amount"],
                "reason": args["p_reason"],
                "ref_id": args["p_ref_id"],
                "meta": dict(args["p_meta"]),
            })
        return _RefundRpc(self.rpc_result)


class Seedance25RefundSourceGuardTests(unittest.TestCase):
    REF_ID = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"
    USER_ID = 123

    def _charge(self, reason="seedance25_video", delta=-17, user_id=USER_ID, meta=None):
        return {
            "id": "ledger-charge-1",
            "telegram_user_id": user_id,
            "delta_tokens": delta,
            "reason": reason,
            "ref_id": self.REF_ID,
            "meta": dict(meta or {}),
        }

    def _refund(self, db, amount=17, reason="seedance25_video_refund", meta=None):
        with (
            patch.object(seedance25_billing, "supabase", db),
            patch.object(seedance25_billing, "resolve_billing_user_id", return_value=self.USER_ID),
        ):
            return seedance25_billing.refund_seedance25_once(
                self.USER_ID, amount, reason=reason, ref_id=self.REF_ID, meta=meta or {}
            )

    def test_seedance_refund_requires_exact_original_debit_before_rpc(self):
        db = _RefundBillingDb([self._charge()])
        self.assertTrue(self._refund(db))
        self.assertEqual(len(db.rpc_calls), 1)
        self.assertEqual(db.rpc_calls[0][0], "nabex_seedance25_refund_once")
        self.assertEqual(db.rpc_calls[0][1]["p_amount"], 17)
        self.assertEqual(db.lookup_filters[0]["reason"], "seedance25_video")

    def test_refund_is_rejected_when_original_debit_is_missing(self):
        db = _RefundBillingDb([])
        with self.assertRaisesRegex(RuntimeError, "Original charge .* is not confirmed"):
            self._refund(db)
        self.assertEqual(db.rpc_calls, [])

    def test_refund_is_rejected_when_requested_amount_exceeds_or_differs_from_debit(self):
        db = _RefundBillingDb([self._charge(delta=-17)])
        with self.assertRaisesRegex(RuntimeError, "Refund amount does not match"):
            self._refund(db, amount=18)
        self.assertEqual(db.rpc_calls, [])

    def test_refund_is_rejected_for_another_users_charge(self):
        db = _RefundBillingDb([self._charge(user_id=999)])
        with self.assertRaisesRegex(RuntimeError, "Original charge .* is not confirmed"):
            self._refund(db)
        self.assertEqual(db.rpc_calls, [])

    def test_refund_reason_must_match_the_source_model_charge_reason(self):
        db = _RefundBillingDb([self._charge(reason="seedance25_video")])
        with self.assertRaisesRegex(RuntimeError, "Original charge .* is not confirmed"):
            self._refund(db, reason="wan3_video_refund")
        self.assertEqual(db.rpc_calls, [])

    def test_rpc_duplicate_is_accepted_only_with_exact_refund_ledger_row(self):
        refund_row = {
            "id": "ledger-refund-1",
            "telegram_user_id": self.USER_ID,
            "delta_tokens": 17,
            "reason": "seedance25_video_refund",
            "ref_id": self.REF_ID,
            "meta": {"stage": "retry"},
        }
        db = _RefundBillingDb([self._charge(), refund_row], rpc_result=False)
        self.assertFalse(self._refund(db))
        self.assertEqual(db.lookup_filters[-1], {
            "telegram_user_id": self.USER_ID,
            "reason": "seedance25_video_refund",
            "ref_id": self.REF_ID,
        })

    def test_rpc_duplicate_without_refund_ledger_row_fails_closed(self):
        db = _RefundBillingDb([self._charge()], rpc_result=False)
        with self.assertRaisesRegex(RuntimeError, "did not confirm a ledger row"):
            self._refund(db)

    def test_rpc_duplicate_with_wrong_user_refund_fails_closed(self):
        refund_row = {
            "id": "ledger-refund-1",
            "telegram_user_id": 999,
            "delta_tokens": 17,
            "reason": "seedance25_video_refund",
            "ref_id": self.REF_ID,
            "meta": {},
        }
        db = _RefundBillingDb([self._charge(), refund_row], rpc_result=False)
        with self.assertRaisesRegex(RuntimeError, "did not confirm a ledger row"):
            self._refund(db)

    def test_rpc_duplicate_with_wrong_amount_refund_fails_closed(self):
        refund_row = {
            "id": "ledger-refund-1",
            "telegram_user_id": self.USER_ID,
            "delta_tokens": 16,
            "reason": "seedance25_video_refund",
            "ref_id": self.REF_ID,
            "meta": {},
        }
        db = _RefundBillingDb([self._charge(), refund_row], rpc_result=False)
        with self.assertRaisesRegex(RuntimeError, "Refund ledger amount does not match"):
            self._refund(db)

    def test_duplicate_refund_ledger_rows_fail_closed(self):
        refund_row = {
            "id": "ledger-refund-1",
            "telegram_user_id": self.USER_ID,
            "delta_tokens": 17,
            "reason": "seedance25_video_refund",
            "ref_id": self.REF_ID,
            "meta": {},
        }
        second = {**refund_row, "id": "ledger-refund-2"}
        db = _RefundBillingDb([self._charge(), refund_row, second], rpc_result=False)
        with self.assertRaisesRegex(RuntimeError, "Multiple refund ledger rows"):
            self._refund(db)

    def test_rpc_success_without_refund_ledger_row_fails_closed(self):
        db = _RefundBillingDb([self._charge()], rpc_result=True, write_refund_on_success=False)
        with self.assertRaisesRegex(RuntimeError, "did not confirm a ledger row"):
            self._refund(db)

    def test_unsupported_refund_reason_fails_closed(self):
        db = _RefundBillingDb([self._charge()])
        with self.assertRaisesRegex(ValueError, "Unsupported atomic refund reason"):
            self._refund(db, reason="arbitrary_credit")
        self.assertEqual(db.rpc_calls, [])

    def test_identifying_metadata_must_match_when_present_on_both_rows(self):
        db = _RefundBillingDb([
            self._charge(meta={"provider": "kie", "model": "seedance25-720p"})
        ])
        with self.assertRaisesRegex(RuntimeError, "metadata field 'model'"):
            self._refund(db, meta={"provider": "kie", "model": "different-model"})
        self.assertEqual(db.rpc_calls, [])

    def test_shared_refund_helper_maps_existing_model_reasons(self):
        mappings = {
            "wan3_video_refund": "wan3_video",
            "gpt_image_26_flare_refund": "gpt_image_26_flare",
            "gpt_image_26_sunburst_refund": "gpt_image_26_sunburst",
            "happywan_video_refund": "happywan_video",
            "nano_banana_3_refund": "nano_banana_3",
        }
        for refund_reason, charge_reason in mappings.items():
            with self.subTest(refund_reason=refund_reason):
                db = _RefundBillingDb([self._charge(reason=charge_reason)])
                self.assertTrue(self._refund(db, reason=refund_reason))
                self.assertEqual(db.lookup_filters[0]["reason"], charge_reason)
                self.assertEqual(len(db.rpc_calls), 1)

    def test_duplicate_source_rows_fail_closed(self):
        db = _RefundBillingDb([self._charge(), self._charge()])
        with self.assertRaisesRegex(RuntimeError, "Multiple source charge rows"):
            self._refund(db)
        self.assertEqual(db.rpc_calls, [])


if __name__ == "__main__":
    unittest.main()
