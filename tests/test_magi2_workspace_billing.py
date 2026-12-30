import asyncio
import os
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import magi2_workspace as workspace
import seedance_standard_toapis as transport
from magi2_video_duration import InvalidMagi2Video
import worker_magi2_export as export_worker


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

    async def test_4k_handoff_charges_seven_and_skips_inline_export(self):
        self.job["request"]["resolution"] = "4K"
        self.job["telegram_chat_id"] = 42
        with patch.dict(os.environ, {"NABEX_MAGI2_4K_EXPORT_QUEUE": "1"}), \
             patch.object(transport, "enqueue", new_callable=AsyncMock) as enqueue:
            self.assertTrue(await workspace.process(self.job))

        export, queue_name = enqueue.call_args.args
        self.assertEqual(queue_name, workspace.EXPORT_QUEUE)
        self.assertEqual(export["job_id"], self.job["generation_id"])
        self.assertEqual(export["telegram_chat_id"], 42)
        self.assertEqual(export["cost_tokens"], 7)
        self.assertEqual(export["billing_fingerprint"], self.settle.call_args.args[-2])
        self.settle.assert_called_once()
        self.archive.assert_not_awaited()

    async def test_producer_retry_leaves_handed_off_job_with_export_worker(self):
        self.job["request"]["resolution"] = "4K"
        self.api.get_workspace_generation_row.return_value = {"status": "completed", "task_id": "provider-id"}
        with patch("queue_redis.reliable_job_was_enqueued", new_callable=AsyncMock, return_value=True):
            self.assertTrue(await workspace.process(self.job))
        self.settle.assert_not_called()
        self.run_provider.assert_not_awaited()

    async def test_export_success_does_not_debit_again(self):
        self.api.get_workspace_generation_row.return_value = {
            "status": "processing", "task_id": "provider-id", "model": "magi-2",
            "resolution": "4K", "duration_sec": 5,
        }
        with patch.object(transport, "resume", new_callable=AsyncMock, return_value=self.run_provider.return_value):
            self.assertTrue(await workspace.process_export(self.job))
        self.settle.assert_not_called()
        self.archive.assert_awaited_once_with(self.api, 42, self.job["generation_id"], self.run_provider.return_value, 5, "4K")

    async def test_magi25_export_reuses_original_task_and_charge(self):
        self.job["model"] = "magi-2.5"
        self.api.get_workspace_generation_row.return_value = {
            "status": "processing", "task_id": "original-id", "model": "magi-2.5",
            "resolution": "4K", "duration_sec": 5,
        }
        with patch.object(transport, "resume", new_callable=AsyncMock, return_value=self.run_provider.return_value) as resume:
            self.assertTrue(await workspace.process_export(self.job))
        resume.assert_awaited_once_with("original-id", model="magi-2.5")
        self.archive.assert_awaited_once()
        self.run_provider.assert_not_awaited()
        self.settle.assert_not_called()

    async def test_export_error_only_refunds_existing_debit(self):
        self.api.get_workspace_generation_row.return_value = {
            "status": "processing", "task_id": "provider-id", "model": "magi-2",
            "resolution": "4K", "duration_sec": 5,
        }
        self.job["billing_fingerprint"] = "original-charge-fingerprint"
        self.archive.side_effect = InvalidMagi2Video("invalid")
        with patch.object(transport, "resume", new_callable=AsyncMock, return_value=self.run_provider.return_value):
            self.assertTrue(await workspace.process_export(self.job))
        self.settle.assert_called_once_with(self.api, 42, self.job["generation_id"], 7, "original-charge-fingerprint", "refund")


class Magi2WorkerRoleTest(IsolatedAsyncioTestCase):
    async def test_two_instances_can_only_start_one_export_consumer(self):
        held = set()
        started = asyncio.Event()
        standby = asyncio.Event()
        consumer = Mock()

        class Lock:
            def __init__(self, key):
                self.key = key

            async def acquire(self, *, blocking):
                if self.key in held:
                    standby.set()
                    return False
                held.add(self.key)
                return True

            async def release(self):
                held.remove(self.key)

        async def consume(queue, _handler, *, admission=None):
            consumer(queue)
            started.set()
            await asyncio.Future()

        redis = SimpleNamespace(lock=lambda key, timeout: Lock(key))
        with patch.object(export_worker, "get_redis", new=AsyncMock(return_value=redis)), \
             patch.object(export_worker, "consume", consume):
            deliver = AsyncMock()
            instances = [asyncio.create_task(export_worker.consume_exports(deliver)) for _ in range(2)]
            try:
                await asyncio.wait_for(asyncio.gather(started.wait(), standby.wait()), 3)
                consumer.assert_called_once_with(workspace.EXPORT_QUEUE)
            finally:
                for task in instances:
                    task.cancel()
                await asyncio.gather(*instances, return_exceptions=True)
        self.assertFalse(held)
