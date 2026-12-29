from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.services import workspace_worker_jobs
import worker_workspace_media
from kling45_kie import Kling45KieError, Kling45TaskFailedError, Kling45TaskPendingError


class Kling45WorkspaceWorkerTests(unittest.IsolatedAsyncioTestCase):
    def _job(self):
        return {
            "job_id": "job-kling45-1",
            "kind": "tg_kling45_video_run",
            "chat_id": 100,
            "user_id": 7,
            "prompt": "A cinematic landscape",
            "duration": 5,
            "resolution": "1080p",
            "aspect_ratio": "16:9",
            "charge_tokens": 20,
            "charge_ref_id": "00000000-0000-0000-0000-000000000123",
        }

    async def test_success_delivers_video_using_same_job(self):
        callback = AsyncMock()
        send = AsyncMock()
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock(
            return_value=("provider-task-1", {"data": {}}, "https://cdn.example/video.mp4")
        )) as run, patch.object(workspace_worker_jobs, "_tg_send_video_url", new=send):
            result = await workspace_worker_jobs.process_tg_kling45_video_job(
                self._job(), on_provider_task_id=callback
            )
        self.assertTrue(result)
        run.assert_awaited_once()
        send.assert_awaited_once_with(100, "https://cdn.example/video.mp4", caption="✅ Kling 4.5 готов")

    async def test_ambiguous_provider_result_is_pending_and_never_refunded(self):
        callback = AsyncMock()
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock(
            side_effect=Kling45TaskPendingError("unknown submission result")
        )), patch("kling45_billing.refund_kling45_once") as refund:
            with self.assertRaises(Kling45TaskPendingError):
                await workspace_worker_jobs.process_tg_kling45_video_job(
                    self._job(), on_provider_task_id=callback
                )
        refund.assert_not_called()

    async def test_terminal_provider_failure_refunds_exact_charge_once(self):
        callback = AsyncMock()
        send = AsyncMock()
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock(
            side_effect=Kling45TaskFailedError("provider terminal failure")
        )), patch("kling45_billing.refund_kling45_once", return_value=True) as refund, \
             patch.object(workspace_worker_jobs, "_tg_send_message", new=send):
            result = await workspace_worker_jobs.process_tg_kling45_video_job(
                self._job(), on_provider_task_id=callback
            )
        self.assertFalse(result)
        refund.assert_called_once_with(
            7, 20,
            ref_id="00000000-0000-0000-0000-000000000123",
            meta={
                "origin": "telegram_kling45",
                "job_id": "job-kling45-1",
                "stage": "provider_terminal_fail",
                "error": "provider terminal failure",
            },
        )
        send.assert_awaited_once()

    async def test_definite_provider_rejection_refunds_exact_charge(self):
        callback = AsyncMock()
        send = AsyncMock()
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock(
            side_effect=Kling45KieError("KIE rejected request: HTTP 400")
        )), patch("kling45_billing.refund_kling45_once", return_value=True) as refund, \
             patch.object(workspace_worker_jobs, "_tg_send_message", new=send):
            result = await workspace_worker_jobs.process_tg_kling45_video_job(
                self._job(), on_provider_task_id=callback
            )
        self.assertFalse(result)
        refund.assert_called_once_with(
            7, 20,
            ref_id="00000000-0000-0000-0000-000000000123",
            meta={
                "origin": "telegram_kling45",
                "job_id": "job-kling45-1",
                "stage": "provider_rejected",
                "error": "KIE rejected request: HTTP 400",
            },
        )
        send.assert_awaited_once()

    async def test_refund_verification_error_keeps_job_retryable(self):
        callback = AsyncMock()
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock(
            side_effect=Kling45TaskFailedError("provider terminal failure")
        )), patch("kling45_billing.refund_kling45_once", side_effect=RuntimeError("refund ledger unavailable")):
            with self.assertRaisesRegex(RuntimeError, "refund ledger unavailable"):
                await workspace_worker_jobs.process_tg_kling45_video_job(
                    self._job(), on_provider_task_id=callback
                )

    def test_worker_queue_must_not_overlap_existing_model_queues(self):
        with patch.object(worker_workspace_media, "KLING45_QUEUE_NAME", "wan3"):
            with self.assertRaisesRegex(RuntimeError, "must be isolated"):
                worker_workspace_media._assert_kling45_queue_isolated()

    def test_worker_queue_accepts_a_distinct_name(self):
        with patch.object(worker_workspace_media, "KLING45_QUEUE_NAME", "kling45-test"):
            worker_workspace_media._assert_kling45_queue_isolated()

    async def test_invalid_job_is_rejected_before_provider_call(self):
        job = self._job()
        job["charge_ref_id"] = ""
        with patch("kling45_runner.run_kling45_task_and_wait", new=AsyncMock()) as run:
            with self.assertRaisesRegex(RuntimeError, "missing chat/user/job/verified charge"):
                await workspace_worker_jobs.process_tg_kling45_video_job(job)
        run.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
