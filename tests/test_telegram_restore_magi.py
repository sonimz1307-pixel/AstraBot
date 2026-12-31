import unittest
from unittest.mock import AsyncMock, Mock, patch

import magi2_workspace
import worker_gen as worker
from app.routers import web_workspace_api as api


class RestoreTelegramArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_restore_uses_only_existing_task_and_preserves_export_parameters(self):
        row = {"status": "completed", "storage_path": "missing.mp4", "task_id": "tsk_vid_existing",
               "model": "muse-video-2", "duration_sec": 5, "resolution": "4K", "file_size_bytes": 51_000_000}
        repaired = {**row, "storage_path": "restored.mp4"}
        supabase = Mock()
        supabase.storage.from_.return_value.create_signed_url.side_effect = RuntimeError({"error": "not_found"})
        with (
            patch.object(api, "supabase", supabase),
            patch.object(api, "get_workspace_generation_row", side_effect=[row, repaired]),
            patch.object(api, "_build_workspace_video_access_urls", side_effect=[
                {"signed_url": None}, {"signed_url": "https://storage.nabex.ru/restored"},
            ]),
            patch.object(worker.seedance_standard_toapis, "delivery_complete", AsyncMock(return_value=False)),
            patch.object(worker.seedance_standard_toapis, "resume", AsyncMock(return_value="https://files2.toapis.xyz/original")) as resume,
            patch.object(worker.seedance_standard_toapis, "run", AsyncMock()) as create,
            patch.object(magi2_workspace, "_archive_exact_video", AsyncMock()) as archive,
            patch.object(worker, "tg_send_message", AsyncMock(return_value=True)) as send,
        ):
            await worker._deliver_magi2_telegram({
                "generation_id": "video", "user_id": 42, "telegram_chat_id": 42, "model": "muse-video-2",
            })
        resume.assert_awaited_once_with("tsk_vid_existing", model="muse-video-2")
        archive.assert_awaited_once_with(api, 42, "video", "https://files2.toapis.xyz/original", 5, "4K", require_audio=True)
        create.assert_not_awaited()
        self.assertIn("https://storage.nabex.ru/restored", send.await_args.args[1])
