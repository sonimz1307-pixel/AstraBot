import asyncio
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import workspace_worker_jobs as jobs


def _provider_modules():
    kie = types.ModuleType("seedance_25_kie")

    class Seedance25KieError(RuntimeError):
        pass

    class Seedance25TaskFailedError(Seedance25KieError):
        pass

    class Seedance25TaskPendingError(Seedance25KieError):
        pass

    class Seedance25PromptValidationError(Seedance25KieError):
        pass

    class Seedance25RequestRejectedError(Seedance25KieError):
        pass

    kie.Seedance25KieError = Seedance25KieError
    kie.Seedance25TaskFailedError = Seedance25TaskFailedError
    kie.Seedance25TaskPendingError = Seedance25TaskPendingError
    kie.Seedance25PromptValidationError = Seedance25PromptValidationError
    kie.Seedance25RequestRejectedError = Seedance25RequestRejectedError
    kie.validate_seedance25_prompt = MagicMock(side_effect=lambda prompt: str(prompt or "").strip())
    kie.normalize_seedance25_model = lambda value: str(value or "seedance25-720p")
    kie.run_seedance25_text_to_video = AsyncMock()
    kie.run_seedance25_omni_reference_urls = AsyncMock()
    kie.upload_seedance25_reference_bytes = MagicMock(return_value="https://storage.example/ref.jpg")
    kie.wait_seedance25_task = AsyncMock(return_value="https://storage.example/result.mp4")

    billing = types.ModuleType("seedance25_billing")
    billing.get_seedance25_charge_amount = MagicMock(return_value=25)
    billing.refund_seedance25_once = MagicMock(return_value=True)
    return kie, billing


class Seedance25WorkerProcessorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.kie, self.billing = _provider_modules()
        self.modules_patch = patch.dict(
            sys.modules,
            {"seedance_25_kie": self.kie, "seedance25_billing": self.billing},
        )
        self.modules_patch.start()
        self.addCleanup(self.modules_patch.stop)
        self.send_video = patch.object(jobs, "_tg_send_video_url", new=AsyncMock()).start()
        self.send_message = patch.object(jobs, "_tg_send_message", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    def _job(self, **updates):
        job = {
            "job_id": "seedance-job-1",
            "chat_id": 1001,
            "user_id": 2002,
            "mode": "text_to_video",
            "prompt": "A cinematic landscape",
            "seedance_model": "seedance25-720p",
            "duration": 5,
            "aspect_ratio": "16:9",
            "charge_tokens": 25,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
            "refund_reason": "seedance25_video_refund",
        }
        job.update(updates)
        return job

    async def test_text_to_video_persists_task_id_before_result_delivery(self):
        async def run_video(**kwargs):
            await kwargs["on_task_id"]("kie-task-123")
            return "https://storage.example/result.mp4"

        self.kie.run_seedance25_text_to_video.side_effect = run_video
        callback = AsyncMock()
        result = await jobs.process_tg_seedance25_video_job(
            self._job(), on_provider_task_id=callback
        )
        self.assertTrue(result)
        callback.assert_awaited_once_with("kie-task-123")
        self.send_video.assert_awaited_once_with(
            1001, "https://storage.example/result.mp4", caption="✅ Seedance 2.5 готов"
        )
        self.billing.refund_seedance25_once.assert_not_called()

    async def test_recovery_polls_existing_task_without_creating_another(self):
        result = await jobs.process_tg_seedance25_video_job(
            self._job(resume_task_id="kie-task-existing")
        )
        self.assertTrue(result)
        self.kie.wait_seedance25_task.assert_awaited_once_with("kie-task-existing")
        self.kie.run_seedance25_text_to_video.assert_not_awaited()

    async def test_explicit_provider_failure_refunds_verified_original_charge(self):
        self.kie.run_seedance25_text_to_video.side_effect = self.kie.Seedance25TaskFailedError(
            "provider terminal fail"
        )
        result = await jobs.process_tg_seedance25_video_job(self._job())
        self.assertFalse(result)
        self.billing.get_seedance25_charge_amount.assert_called_once_with(
            2002, ref_id="12345678-1234-4234-8234-123456789abc"
        )
        self.billing.refund_seedance25_once.assert_called_once()
        self.send_message.assert_awaited_once()

    async def test_unknown_create_task_outcome_is_not_refunded_or_replayed(self):
        self.kie.run_seedance25_text_to_video.side_effect = RuntimeError("network timeout")
        with self.assertRaises(jobs.Seedance25SubmissionUnknownError):
            await jobs.process_tg_seedance25_video_job(self._job())
        self.billing.refund_seedance25_once.assert_not_called()
        self.send_message.assert_awaited_once()
        self.kie.run_seedance25_text_to_video.assert_awaited_once()

    async def test_local_prompt_validation_failure_is_refunded_before_provider_call(self):
        self.kie.validate_seedance25_prompt.side_effect = self.kie.Seedance25PromptValidationError(
            "prompt exceeds the NABEX limit"
        )
        result = await jobs.process_tg_seedance25_video_job(self._job())
        self.assertFalse(result)
        self.kie.run_seedance25_text_to_video.assert_not_awaited()
        self.billing.refund_seedance25_once.assert_called_once()
        self.assertIn("Токены возвращены", self.send_message.await_args.args[1])

    async def test_explicit_kie_request_rejection_is_refunded_not_marked_unknown(self):
        self.kie.run_seedance25_text_to_video.side_effect = self.kie.Seedance25RequestRejectedError(
            "prompt length exceeds provider maximum"
        )
        result = await jobs.process_tg_seedance25_video_job(self._job())
        self.assertFalse(result)
        self.billing.refund_seedance25_once.assert_called_once()
        self.assertIn("KIE отклонил запрос", self.send_message.await_args.args[1])
        self.assertNotIn("списание сохранено для проверки", self.send_message.await_args.args[1])

    async def test_invalid_refund_reason_fails_closed_before_provider_call(self):
        with self.assertRaisesRegex(RuntimeError, "invalid refund reason"):
            await jobs.process_tg_seedance25_video_job(
                self._job(refund_reason="unexpected_refund_reason")
            )
        self.kie.run_seedance25_text_to_video.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
