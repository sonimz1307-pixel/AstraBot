"""Workspace Seedance 2.5 refund confirmation tests; no Supabase calls are made."""
import unittest
from unittest.mock import patch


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

    async def test_existing_refund_ledger_confirms_idempotent_replay(self):
        ref_id = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"

        with (
            patch.object(web_workspace_api, "refund_seedance25_once", return_value=False),
            patch.object(web_workspace_api, "ledger_ref_exists", return_value=True) as ledger_check,
        ):
            await web_workspace_api._workspace_seedance25_refund_confirmed(
                user_id=123, tokens=17, reason="seedance25_video_refund",
                ref_id=ref_id, meta={"stage": "retry"},
            )

        ledger_check.assert_called_once_with(
            reason="seedance25_video_refund", ref_id=ref_id
        )

    async def test_unconfirmed_refund_fails_closed(self):
        ref_id = "4ac7662c-0ad8-4a63-a5d4-c055bb9d236a"

        with (
            patch.object(web_workspace_api, "refund_seedance25_once", return_value=False),
            patch.object(web_workspace_api, "ledger_ref_exists", return_value=False),
            patch.object(web_workspace_api, "add_tokens") as legacy_refund,
        ):
            with self.assertRaisesRegex(RuntimeError, "refund was not confirmed"):
                await web_workspace_api._workspace_seedance25_refund_confirmed(
                    user_id=123, tokens=17, reason="seedance25_video_refund",
                    ref_id=ref_id, meta={"stage": "route"},
                )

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


if __name__ == "__main__":
    unittest.main()
