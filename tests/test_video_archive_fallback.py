import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from app.routers import web_workspace_api as api


class VideoArchiveFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_signing_does_not_invent_public_storage_url(self):
        db = Mock()
        storage = db.storage.from_.return_value
        storage.create_signed_url.side_effect = RuntimeError("Object not found")
        fallback = "https://media.pixverse.ai/video.mp4"
        with patch.object(api, "supabase", db):
            access = api._build_workspace_video_access_urls(storage_path="owner/file.mp4", fallback_url=fallback)
        self.assertEqual(access, {"signed_url": None, "video_url": fallback, "download_url": fallback})
        storage.get_public_url.assert_not_called()

    async def test_download_retries_known_provider_if_signed_object_is_missing(self):
        db = Mock()
        row = {"id": "video", "storage_path": "owner/file.mp4", "status": "completed",
               "provider_video_url": "https://media.pixverse.ai/video.mp4", "mime_type": "video/mp4"}
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.is_.return_value.limit.return_value.execute.return_value = SimpleNamespace(data=[row])
        signed = "https://storage.nabex.ru/storage/v1/object/sign/workspace-videos/owner/file.mp4"
        download = AsyncMock(side_effect=[HTTPException(404), "stream"])
        with (
            patch.object(api, "supabase", db),
            patch("app.services.kling4_service.workspace_job", return_value=None),
            patch.object(api, "_build_workspace_video_access_urls", return_value={"signed_url": signed}),
            patch.object(api, "_proxy_workspace_video_download", download),
        ):
            self.assertEqual(await api.workspace_history_download_item("video", {"telegram_user_id": 42}), "stream")
        self.assertEqual(download.await_args_list[0].kwargs["source_url"], signed)
        self.assertEqual(download.await_args_list[1].kwargs["source_url"], row["provider_video_url"])
        self.assertFalse(download.await_args_list[1].kwargs["follow_redirects"])

    async def test_untrusted_alternate_is_not_a_provider_fallback(self):
        self.assertIsNone(api._workspace_provider_video_fallback("https://media.pixverse.ai.evil.invalid/video.mp4"))
        self.assertIsNone(api._workspace_provider_video_fallback("https://account@media.pixverse.ai/video.mp4"))
        self.assertIsNone(api._workspace_provider_video_fallback("http://media.pixverse.ai/video.mp4"))
