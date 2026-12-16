"""Seedance 2.5 Telegram worker mode routing tests; no provider calls are made."""
import unittest
from unittest.mock import AsyncMock, Mock, patch

import worker_redactor


class Seedance25WorkerModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_to_video_uploads_image_and_uses_reference_api(self):
        job = {
            "job_id": "seedance25-test-job",
            "user_id": 42,
            "chat_id": 42,
            "submission_nonce": "seedance25-test-nonce",
            "charge_tokens": 12,
            "charge_ref_id": "seedance25-test-charge",
            "refund_reason": "seedance25_video_refund",
            "mode": "image_to_video",
            "prompt": "A calm cinematic shot.",
            "seedance_model": "seedance25-720p",
            "duration": 5,
            "aspect_ratio": "16:9",
            "image_file_ids": ["telegram-image-1"],
            "video_file_ids": [],
            "audio_file_ids": [],
        }

        async def submit_reference_job(**kwargs):
            await kwargs["on_task_id"]("kie-task-123")
            return "https://example.invalid/seedance25-result.mp4"

        reference_submit = AsyncMock(side_effect=submit_reference_job)
        text_submit = AsyncMock()
        download = AsyncMock(return_value=b"png-fixture-bytes")
        upload = Mock(return_value="https://storage.example.invalid/reference.png")
        send_video = AsyncMock()
        persist_task_id = AsyncMock()

        with (
            patch.object(worker_redactor, "get_reliable_job_state", new=AsyncMock(return_value={})),
            patch.object(worker_redactor, "set_reliable_submission_status", new=AsyncMock(return_value=True)),
            patch.object(worker_redactor, "clear_reliable_user_settlement_block", new=AsyncMock()),
            patch.object(worker_redactor, "_seedance25_load_task_id_from_ledger", new=Mock(return_value="")),
            patch.object(worker_redactor, "_download_tg_file_id", new=download),
            patch.object(worker_redactor, "upload_seedance25_reference_bytes", new=upload),
            patch.object(worker_redactor, "run_seedance25_omni_reference_urls", new=reference_submit),
            patch.object(worker_redactor, "run_seedance25_text_to_video", new=text_submit),
            patch.object(worker_redactor, "_seedance25_persist_tg_task_id_reliably", new=persist_task_id),
            patch.object(worker_redactor, "tg_send_video_url", new=send_video),
            patch.object(worker_redactor, "set_reliable_job_state", new=AsyncMock()),
        ):
            await worker_redactor._handle_seedance25(job)

        download.assert_awaited_once_with("telegram-image-1")
        upload.assert_called_once_with(42, "image", 1, b"png-fixture-bytes")
        reference_submit.assert_awaited_once()
        kwargs = reference_submit.await_args.kwargs
        self.assertEqual(kwargs["reference_image_urls"], ["https://storage.example.invalid/reference.png"])
        self.assertEqual(kwargs["reference_video_urls"], [])
        self.assertEqual(kwargs["reference_audio_urls"], [])
        text_submit.assert_not_awaited()
        persist_task_id.assert_awaited_once()
        send_video.assert_awaited_once_with(
            42,
            "https://example.invalid/seedance25-result.mp4",
            caption="✅ Seedance 2.5 готов",
        )
