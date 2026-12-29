import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import nano_banana_pro_new_kie as handler


class NanoBananaProRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_to_image_all_sizes(self):
        for size in ("1K", "2K", "4K"):
            with self.subTest(size=size):
                client = AsyncMock()
                client.__aenter__.return_value = client
                client.post.return_value = httpx.Response(200, json={"id": "image-task"},
                                                          request=httpx.Request("POST", "https://example.invalid"))
                client.get.return_value = httpx.Response(200, json={
                    "status": "completed", "result": {"data": [{"url": "https://example.invalid/result.png"}]}
                }, request=httpx.Request("GET", "https://example.invalid"))
                png = b"\x89PNG\r\n\x1a\n" + bytes(16)
                with patch.dict(os.environ, {"NANO_BANANA_PRO_NEW_PROVIDER": "toapis",
                                             "TOAPIS_NANO_BANANA_PRO_KEY": "unit-test"}), \
                     patch.object(httpx, "AsyncClient", return_value=client), \
                     patch.object(handler, "_download_bytes", new=AsyncMock(return_value=png)):
                    self.assertEqual(await handler.handle_nano_banana_pro_new("robot", resolution=size), (png, "png"))
                self.assertEqual(client.post.await_args.kwargs["json"]["metadata"]["resolution"], size)
                client.post.assert_awaited_once()
                client.get.assert_awaited_once()

    async def test_missing_toapis_key_keeps_kie(self):
        png = b"\x89PNG\r\n\x1a\n" + bytes(16)
        with (
            patch.dict(os.environ, {
                "NANO_BANANA_PRO_NEW_PROVIDER": "toapis",
                "TOAPIS_NANO_BANANA_PRO_KEY": "",
            }),
            patch.object(httpx, "AsyncClient"),
            patch.object(handler, "_kie_request_json", new=AsyncMock(
                return_value={"data": {"taskId": "kie-task"}}
            )) as kie_request,
            patch.object(handler, "_poll_task", new=AsyncMock(return_value="https://example.invalid/result.png")),
            patch.object(handler, "_download_bytes", new=AsyncMock(return_value=png)),
            patch("nano_banana_pro_toapis.submit", new=AsyncMock()) as toapis_submit,
        ):
            self.assertEqual(await handler.handle_nano_banana_pro_new("robot"), (png, "png"))
        kie_request.assert_awaited_once()
        toapis_submit.assert_not_awaited()
