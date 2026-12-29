import unittest
from unittest.mock import AsyncMock, Mock, patch

import seed_audio_toapis as provider
import video_dubbing as jobs
import video_dubbing_telegram as telegram


class DubbingTests(unittest.IsolatedAsyncioTestCase):
    def test_quote_bills_each_started_five_seconds(self):
        self.assertEqual(provider.quote(4.9), (5, 1))
        self.assertEqual(provider.quote(5.01), (6, 2))
        self.assertEqual(provider.quote(27.0), (27, 6))
        self.assertEqual(provider.quote(360.0), (360, 72))
        with self.assertRaises(ValueError):
            provider.quote(float("nan"))

    async def test_launch_rejects_a_different_quote_without_queueing(self):
        row = {"status": "quoted", "cost_tokens": 6}
        with patch.object(jobs, "get_job", return_value=row), patch.object(jobs.queue, "enqueue", new_callable=AsyncMock) as queue:
            with self.assertRaises(ValueError):
                await jobs.launch(123, "job", 5)
            queue.assert_not_awaited()

    async def test_terminal_failure_waits_for_confirmed_refund(self):
        row = {"id": "job", "status": "queued", "chat_id": 123, "user_id": 123,
               "source_upload_id": "upload", "target_language": "en", "task_id": None}
        failed = {**row, "status": "failed", "refunded_at": "now"}
        debit = Mock(side_effect=["charged", "refunded"])
        notify = AsyncMock()
        with patch.dict("os.environ", {provider.KEY_ENV: "test"}), patch.object(jobs, "_settle", debit), \
             patch.object(jobs, "get_job", side_effect=[row, failed]), \
             patch("app.services.workspace_worker_jobs._workspace_upload_url", return_value="https://nabex.ru/test.mp4"), \
             patch.object(provider, "dub", side_effect=provider.DubbingFailed()):
            await jobs.process("job", notify)
        self.assertEqual([call.args for call in debit.call_args_list], [("job", "charge"), ("job", "refund")])
        notify.assert_awaited_once_with(failed)

    async def test_telegram_delivers_video_and_srt_separately(self):
        row = {"id": "job", "chat_id": 123, "status": "completed", "video_sent": False,
               "subtitles_sent": False, "video_url": "video", "subtitles_url": "subtitle"}
        video, document = AsyncMock(), AsyncMock(return_value=1)
        with patch.object(jobs, "_update") as write:
            await telegram.deliver(row, AsyncMock(), video, document)
        video.assert_awaited_once_with(123, "video", "Перевод видео готов")
        document.assert_awaited_once_with(123, "subtitle")
        self.assertEqual([call.args for call in write.call_args_list], [
            ("job", {"video_sent": True}), ("job", {"subtitles_sent": True}),
        ])
