import json
import unittest
from unittest.mock import AsyncMock

import httpx

from nano_banana_3_kie import (
    build_payload, handle_nano_banana_3_kie, KIE_CREDITS,
    NanoBanana3PreflightError, NanoBanana3PendingError, NanoBanana3TaskFailed,
)


class NanoBanana3Tests(unittest.IsolatedAsyncioTestCase):
    def transport(self, seen, state="success"):
        def handler(request):
            seen.append(request)
            if request.url.path.endswith("/createTask"):
                return httpx.Response(200, json={"code": 200, "data": {"taskId": "nb3-test"}})
            if request.url.path.endswith("/recordInfo"):
                return httpx.Response(200, json={"code": 200, "data": {"state": state,
                    "resultJson": json.dumps({"resultUrls": ["https://images.example.test/result.png"]})}})
            if request.url.host == "images.example.test":
                return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nmock")
            raise AssertionError("Unexpected mock request")
        return httpx.MockTransport(handler)

    def test_tariffs_and_resolutions(self):
        self.assertEqual(KIE_CREDITS, {"1K": 4, "2K": 6, "4K": 9, "8K": 18})
        for size in KIE_CREDITS:
            self.assertEqual(build_payload("test", resolution=size)["input"]["resolution"], size)

    def test_all_documented_aspect_ratios(self):
        from nano_banana_3_kie import ALLOWED_RATIOS
        self.assertEqual(ALLOWED_RATIOS, {"auto", "1:1", "2:3", "3:2", "1:4", "4:1", "3:4", "4:3", "4:5", "5:4", "1:8", "8:1", "9:16", "16:9", "21:9"})
        for ratio in ALLOWED_RATIOS - {"auto"}:
            self.assertEqual(build_payload("test", aspect_ratio=ratio)["input"]["aspect_ratio"], ratio)

    def test_edit_payload(self):
        refs = ["https://storage.example.test/ref.png"] * 14
        payload = build_payload("edit", mode="image_to_image", source_image_urls=refs,
            background="transparent", output_format="webp")
        self.assertEqual(payload["model"], "nano-banana-3")
        self.assertEqual(payload["input"]["image_input"], refs)
        self.assertNotIn("quality", payload["input"])

    def test_invalid_parameters(self):
        for kwargs in ({"resolution": "16K"}, {"background": "transparent", "output_format": "jpeg"},
                       {"mode": "image_to_image"}, {"mode": "image_to_image", "source_image_urls": ["https://example.test/a"] * 15},
                       {"mode": "image_to_image", "source_image_urls": ["https://api.telegram.org/file/botSECRET/a"]},
                       {"mode": "image_to_image", "source_image_urls": ["http://example.test/a"]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build_payload("test", **kwargs)

    async def test_generate_and_persist_task(self):
        seen = []
        save = AsyncMock()
        marker = AsyncMock()
        image, ext = await handle_nano_banana_3_kie("test", resolution="8K", api_token="mock",
            transport=self.transport(seen), before_submit=marker, on_task_id=save)
        marker.assert_awaited_once()
        save.assert_awaited_once_with("nb3-test")
        self.assertEqual(json.loads(seen[0].content)["model"], "nano-banana-3")
        self.assertEqual(seen[1].url.params["taskId"], "nb3-test")
        self.assertEqual(ext, "png")
        self.assertTrue(image.startswith(b"\x89PNG"))

    async def test_resume_without_new_charge(self):
        seen = []
        marker = AsyncMock()
        await handle_nano_banana_3_kie("test", api_token="mock", transport=self.transport(seen),
            resume_task_id="saved-task", before_submit=marker)
        marker.assert_not_awaited()
        self.assertFalse(any(r.method == "POST" for r in seen))
        self.assertEqual(seen[0].url.params["taskId"], "saved-task")

    async def test_missing_token_and_invalid_payload_no_requests(self):
        seen = []
        for kwargs in ({"api_token": ""}, {"api_token": "mock", "resolution": "16K"}):
            with self.assertRaises(NanoBanana3PreflightError):
                await handle_nano_banana_3_kie("test", transport=self.transport(seen), **kwargs)
        self.assertEqual(seen, [])

    async def test_terminal_failure(self):
        seen = []
        with self.assertRaises(NanoBanana3TaskFailed):
            await handle_nano_banana_3_kie("test", api_token="mock", transport=self.transport(seen, "fail"))
        self.assertEqual(sum(r.method == "POST" for r in seen), 1)

    async def test_lost_create_response_not_retried(self):
        seen = []
        def handler(request):
            seen.append(request)
            raise httpx.ReadTimeout("mock lost response", request=request)
        with self.assertRaises(NanoBanana3PendingError):
            await handle_nano_banana_3_kie("test", api_token="mock", transport=httpx.MockTransport(handler))
        self.assertEqual(len(seen), 1)

    async def test_unknown_status_preserves_task(self):
        seen = []
        with self.assertRaises(NanoBanana3PendingError):
            await handle_nano_banana_3_kie("test", api_token="mock", transport=self.transport(seen, "unknown"))
        self.assertEqual(sum(r.method == "POST" for r in seen), 1)
