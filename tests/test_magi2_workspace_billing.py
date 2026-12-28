import os
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import magi2_workspace as workspace
import seedance_standard_toapis as transport
from magi2_video_duration import InvalidMagi2Video


class Magi2WorkspaceSettlementTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = {
            "job_id": str(uuid4()), "generation_id": str(uuid4()), "user_id": 42,
            "request": {"duration": 5, "prompt": "Gift hand-off"},
            "cost_tokens": 7,
        }
        self.api = SimpleNamespace(
            get_workspace_generation_row=Mock(return_value={"status": "queued"}),
            _update_workspace_generation=Mock(),
            _mark_workspace_generation_failed=Mock(),
        )
        self.archive = AsyncMock()
        self.run_provider = AsyncMock(return_value="https://files.toapis.com/video.mp4")
        self.settle = Mock(side_effect=lambda *args: "charged" if args[-1] == "charge" else "refunded")
        package = SimpleNamespace(web_workspace_api=self.api)
        for patcher in (
            patch.dict(sys.modules, {"app.routers": package, "app.routers.web_workspace_api": self.api}),
            patch.dict(os.environ, {"TOAPIS_MAGI2_KEY": "fixture"}),
            patch.object(transport, "run", self.run_provider),
            patch.object(workspace, "_settle", self.settle),
            patch.object(workspace, "_archive_exact_video", self.archive),
            patch.object(workspace.shutil, "which", return_value="fixture"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_success_charges_seven_and_publishes_result(self):
        await workspace.process(self.job)
        self.assertEqual(self.settle.call_count, 1)
        self.assertEqual(self.settle.call_args.args[3], 7)
        self.assertEqual(self.settle.call_args.args[-1], "charge")
        self.archive.assert_awaited_once_with(
            self.api, 42, self.job["generation_id"], self.run_provider.return_value, 5, "1080p",
        )

    async def test_job_queued_before_price_change_keeps_previous_charge(self):
        del self.job["cost_tokens"]
        await workspace.process(self.job)
        self.assertEqual(self.settle.call_args.args[3], 15)

    async def test_terminal_failure_refunds_same_debit(self):
        self.run_provider.side_effect = transport.ToAPIsFailed("rejected")
        await workspace.process(self.job)
        debit, refund = (call.args for call in self.settle.call_args_list)
        self.assertEqual(debit[:-1], refund[:-1])
        self.assertEqual((debit[-1], refund[-1]), ("charge", "refund"))
        self.api._mark_workspace_generation_failed.assert_called_once_with(
            self.job["generation_id"],
            "ToAPIs отклонил задачу. Возврат на баланс: 7 ток.",
            error_code="provider_error",
        )
        self.archive.assert_not_awaited()

    async def test_unusable_video_refunds_same_debit(self):
        self.archive.side_effect = InvalidMagi2Video("invalid")
        await workspace.process(self.job)
        debit, refund = (call.args for call in self.settle.call_args_list)
        self.assertEqual(debit[:-1], refund[:-1])
        self.assertEqual((debit[-1], refund[-1]), ("charge", "refund"))
        self.assertEqual(
            self.api._mark_workspace_generation_failed.call_args.kwargs["error_code"], "video_duration_error",
        )

    async def test_archive_transport_failure_keeps_job_recoverable(self):
        self.archive.side_effect = OSError("temporary upload failure")
        with self.assertRaises(OSError):
            await workspace.process(self.job)
        self.settle.assert_called_once()
        self.api._mark_workspace_generation_failed.assert_not_called()

    async def test_timeout_leaves_task_recoverable_without_refund(self):
        self.run_provider.side_effect = transport.ToAPIsPending("pending")
        with self.assertRaises(transport.ToAPIsPending):
            await workspace.process(self.job)
        self.settle.assert_called_once()
        self.api._mark_workspace_generation_failed.assert_not_called()
