"""Exercise the actual worker functions without importing live service clients."""
import ast
import asyncio
import json
from pathlib import Path
import tempfile
from typing import BinaryIO, Optional
import unittest
from unittest.mock import AsyncMock, patch

import httpx


class VideoFallback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tree = ast.parse((Path(__file__).parents[1] / "worker_gen.py").read_text(encoding="utf8"))
        tree.body = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                     and node.name in {"tg_send_video_from_url", "tg_send_video_bytes"}]
        self.message = AsyncMock()
        scope = dict(globals(), TG_API="https://telegram.invalid", tg_send_message=self.message,
                     workspace_storage_download_url=lambda url: url)
        exec(compile(tree, "worker_gen.py", "exec"), scope)
        self.send = scope["tg_send_video_from_url"]
        self.files = []
        self.calls = []
        self.url = "https://media.invalid/video"
        self.direct = False
        self.failure = None

    async def run_send(self, *, reply_markup=None):
        real_client = httpx.AsyncClient
        real_file = tempfile.TemporaryFile

        def new_file(**kwargs):
            self.files.append(real_file(**kwargs))
            return self.files[-1]

        async def handler(request):
            self.calls.append(request.method)
            if len(self.calls) == 1:
                return httpx.Response(200, json={"ok": self.direct})
            if request.method == "GET":
                if self.failure:
                    raise self.failure
                return httpx.Response(200, content=b"x" * 600000 + b"END")
            self.body = request.content
            return httpx.Response(200, json={"ok": True})

        with patch.object(httpx, "AsyncClient", lambda **kw: real_client(
                transport=httpx.MockTransport(handler), **kw)), patch.object(
                tempfile, "TemporaryFile", new_file):
            await self.send(42, self.url, "caption", reply_markup=reply_markup)

    async def test_direct(self):
        self.direct = True
        await self.run_send()
        self.assertEqual(self.calls, ["POST"])
        self.assertFalse(self.files)

    async def test_multipart(self):
        await self.run_send()
        self.assertEqual(self.calls, ["POST", "GET", "POST"])
        self.assertIn(b"x" * 600000 + b"END", self.body)
        self.assertIn(b'filename="seedance.mp4"', self.body)
        self.assertTrue(self.files[0].closed)
        self.message.assert_not_awaited()

    async def test_multipart_keeps_the_voiceover_button(self):
        await self.run_send(reply_markup={"inline_keyboard": [[{"text": "Voiceover", "web_app": {
            "url": "https://editor.test/workspace/video-editor-v2?mode=voiceover&generation_id=source",
        }}]]})
        self.assertIn(b'name="reply_markup"', self.body)
        self.assertIn(b"generation_id=source", self.body)

    async def test_failure(self):
        self.failure = httpx.ReadError("offline")
        await self.run_send()
        self.assertTrue(self.files[0].closed)
        self.assertIn(self.url, self.message.await_args.args[1])

    async def test_cancel(self):
        self.failure = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.run_send()
        self.assertTrue(self.files[0].closed)
        self.message.assert_not_awaited()
