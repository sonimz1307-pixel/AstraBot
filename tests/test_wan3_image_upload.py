import ast
import httpx
import os
import sys
import types
import unittest

from pathlib import Path
from unittest.mock import AsyncMock, patch
from typing import Dict, Any, Optional, Callable


class Wan3KieError(RuntimeError):
    pass


class Wan3UploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tree = ast.parse(
            (Path(__file__).resolve().parents[1] / "wan3_kie.py").read_text()
        )
        names = {
            "_prepare_kie_image_inputs",
            "_guess_media",
            "_run_task",
        }
        nodes = [
            n for n in tree.body
            if getattr(n, "name", "") in names
        ]
        self.wait = AsyncMock(return_value="video")
        self.ns = dict(globals(), wait_wan3_task=self.wait)
        exec(
            compile(ast.Module(body=nodes, type_ignores=[]),
                    "wan3_kie.py", "exec"),
            self.ns,
        )
        self.prepare = self.ns["_prepare_kie_image_inputs"]
        self.url = (
            "https://storage.nabex.ru/storage/v1/object/public/"
            "test/wan3_inputs/1/123456789_1_image.png"
        )
        self.png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        self.upload = AsyncMock(return_value="https://example.com/image.png")
        fake = types.ModuleType("kling3_motion_kie")
        fake.upload_kie_file_stream_bytes = self.upload

        env = patch.dict(os.environ, {
            "WAN3_KIE_IMAGE_UPLOAD_ENABLED": "1",
            "SUPABASE_BUCKET": "test",
            "WORKSPACE_STORAGE_PUBLIC_URL": "https://storage.nabex.ru",
        })
        modules = patch.dict(sys.modules, {"kling3_motion_kie": fake})
        env.start()
        modules.start()
        self.addCleanup(env.stop)
        self.addCleanup(modules.stop)

        self.client = httpx.AsyncClient
        self.requests = []
        self.response = httpx.Response(200, content=self.png)

        def handler(request):
            self.requests.append(request)
            return self.response

        def client(*args, **kwargs):
            return self.client(
                transport=httpx.MockTransport(handler),
                **kwargs,
            )

        mock = patch.object(httpx, "AsyncClient", client)
        mock.start()
        self.addCleanup(mock.stop)

    async def test_disabled(self):
        with patch.dict(os.environ, {"WAN3_KIE_IMAGE_UPLOAD_ENABLED": "0"}):
            payload = {"first_frame_url": self.url}
            self.assertEqual(await self.prepare(payload), payload)
            self.assertFalse(self.requests)

    async def test_upload(self):
        result = await self.prepare({"first_frame_url": self.url})
        self.assertEqual(result["first_frame_url"], self.upload.return_value)

    async def test_deduplication(self):
        await self.prepare({"reference_image_urls": [self.url, self.url]})
        self.upload.assert_awaited_once()

    async def test_external_url(self):
        url = "https://example.org/image.png"
        self.assertEqual(
            await self.prepare({"first_frame_url": url}),
            {"first_frame_url": url},
        )
        self.assertFalse(self.requests)

    async def test_wrong_storage_path(self):
        url = self.url.replace("wan3_inputs", "other_inputs")
        await self.prepare({"first_frame_url": url})
        self.assertFalse(self.requests)

    async def test_upload_failure(self):
        self.upload.side_effect = RuntimeError("mock error")
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_size_limit(self):
        self.response = httpx.Response(
            200, content=b"x" * (20 * 1024 * 1024 + 1)
        )
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_wrong_bucket(self):
        url = self.url.replace(
            "/public/test/", "/public/other/"
        )
        payload = {"first_frame_url": url}
        self.assertEqual(await self.prepare(payload), payload)
        self.assertFalse(self.requests)

    async def test_missing_bucket(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"SUPABASE_BUCKET": ""}):
            with self.assertRaises(Wan3KieError):
                await self.prepare({"first_frame_url": self.url})
        self.assertFalse(self.requests)

    async def test_disabled_without_bucket(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {
            "SUPABASE_BUCKET": "",
            "WAN3_KIE_IMAGE_UPLOAD_ENABLED": "0",
        }):
            payload = {"first_frame_url": self.url}
            self.assertEqual(await self.prepare(payload), payload)
        self.assertFalse(self.requests)

    async def test_insecure_upload_url(self):
        self.upload.return_value = "http://example.org/image.png"
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_upload_url_with_credentials(self):
        self.upload.return_value = "https://user@example.org/image.png"
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_preserve_generation_parameters(self):
        payload = {
            "first_frame_url": self.url,
            "last_frame_url": self.url,
            "prompt": "Test prompt",
            "duration": 15,
            "resolution": "720p",
            "reference_audio_urls": ["https://example.org/audio.mp3"],
        }
        original = dict(payload)
        expected = dict(payload)
        expected["first_frame_url"] = self.upload.return_value
        expected["last_frame_url"] = self.upload.return_value
        self.assertEqual(await self.prepare(payload), expected)
        self.assertEqual(payload, original)
        self.upload.assert_awaited_once()

    async def test_redirect(self):
        self.response = httpx.Response(
            302, headers={"Location": "http://127.0.0.1/"}
        )
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})
        self.assertEqual(len(self.requests), 1)

    async def test_invalid_image(self):
        self.response = httpx.Response(200, content=b"invalid")
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_missing_image(self):
        self.response = httpx.Response(404)
        with self.assertRaises(Wan3KieError):
            await self.prepare({"first_frame_url": self.url})

    async def test_resume(self):
        self.ns["_prepare_kie_image_inputs"] = AsyncMock(
            side_effect=AssertionError("Unexpected preparation")
        )
        result = await self.ns["_run_task"](
            input_payload={}, resume_task_id="existing-task"
        )
        self.assertEqual(result, "video")
        self.wait.assert_awaited_once_with("existing-task")
        self.assertFalse(self.requests)


if __name__ == "__main__":
    unittest.main()
