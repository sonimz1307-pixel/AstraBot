import asyncio
from pathlib import Path
import tempfile
import textwrap
import tracemalloc
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from media_files import MediaFiles, MediaTooLarge

MAIN = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf8")


class Stream(httpx.AsyncByteStream):
    def __init__(self, blocks, failure=None):
        self.blocks = blocks
        self.count = 0
        self.failure = failure

    async def __aiter__(self):
        for _ in range(self.blocks):
            self.count += 1
            yield b"x" * 65536
        if self.failure:
            raise self.failure


class GalleryDownload(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        real = httpx.AsyncClient
        self.requests = []
        self.files = []
        self.headers = {}
        self.body = lambda request: Stream(5)

        def handler(request):
            self.requests.append(request.url.path)
            return httpx.Response(200, stream=self.body(request), headers=self.headers)

        def open_file(**kwargs):
            stream = tempfile.TemporaryFile(**kwargs)
            self.files.append(stream)
            return stream

        self.enterContext(patch("media_files.TemporaryFile", open_file))
        self.enterContext(patch.object(httpx, "AsyncClient", lambda **kw: real(
            transport=httpx.MockTransport(handler), **kw)))

    def tearDown(self):
        self.assertTrue(all(f.closed for f in self.files))

    async def test_order_and_duplicate_after_send_failure(self):
        start = MAIN.index('            if action == "download_all":',
                           MAIN.index('filename=f"midjourney_{index + 1}'))
        end = MAIN.index('            if action == "prompt":', start)
        branch = textwrap.indent(textwrap.dedent(MAIN[start:end]), "    ")
        sent = []
        self.body = lambda request: httpx.ByteStream(request.url.path.encode())

        async def send(chat_id, data, **kwargs):
            sent.append((data.read(), kwargs["filename"]))
            if len(sent) == 2:
                raise RuntimeError("offline")

        scope = dict(action="download_all", chat_id=1, tg_send_message=AsyncMock(),
                     session={"images": [{"url": "https://example.invalid/" + i} for i in "abbcd"]},
                     MediaFiles=MediaFiles, tg_send_document_bytes=send)
        exec("async def run():\n" + branch, scope)
        self.assertEqual(await scope["run"](), {"ok": True})
        self.assertEqual(sent, [(("/" + c).encode(), f"midjourney_{i}.jpg")
                                for i, c in enumerate("abbc", 1)])
        self.assertEqual(self.requests, ["/a", "/b", "/c"])
        self.assertEqual(scope["tg_send_message"].await_count, 2)

    async def test_stream_peak_and_request_isolation(self):
        self.body = lambda request: Stream(256)
        tracemalloc.start()
        try:
            for _ in range(2):
                with MediaFiles() as media:
                    handle = await media.get("https://example.invalid/a")
                    self.assertEqual(handle.seek(0, 2), 16 * 1024**2)
                    self.assertEqual((await media.get("https://example.invalid/a")).tell(), 0)
            self.peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(self.peak, 3 * 1024**2)
        self.assertEqual(self.requests, ["/a", "/a"])

    async def test_cancel_releases_partial_file_without_caching(self):
        self.body = lambda request: Stream(5, asyncio.CancelledError())
        with MediaFiles() as media:
            with self.assertRaises(asyncio.CancelledError):
                await media.get("https://example.invalid/a")
            self.assertTrue(self.files[0].closed)
            self.body = lambda request: Stream(1)
            handle = await media.get("https://example.invalid/a")
            self.assertEqual(len(handle.read()), 65536)
        self.assertEqual(len(self.requests), 2)

    async def test_unknown_size_stops_early(self):
        stream = Stream(100)
        self.body = lambda request: stream
        with MediaFiles(limit=262144) as media:
            with self.assertRaises(MediaTooLarge):
                await media.get("https://example.invalid/large")
        self.assertLess(stream.count, 100)

    async def audio(self):
        start = MAIN.index("async def tg_send_audio_from_url(")
        end = MAIN.index("async def tg_send_chat_action", start)
        self.sent = []

        async def send(chat_id, data, **kwargs):
            self.sent.append(data.read())
            if len(self.sent) == 1:
                raise RuntimeError("audio rejected")

        self.message = AsyncMock()
        scope = dict(MediaFiles=MediaFiles, tg_send_audio_bytes=send,
                     tg_send_document_bytes=send, tg_send_message=self.message)
        exec("from __future__ import annotations\n" + MAIN[start:end], scope)
        await scope["tg_send_audio_from_url"](1, "https://example.invalid/song")

    async def test_audio_fallback_rewinds(self):
        await self.audio()
        self.assertEqual(self.sent, [b"x" * (5 * 65536)] * 2)
        self.assertEqual(self.requests, ["/song"])
        self.message.assert_not_awaited()

    async def test_oversize_audio_skips_body(self):
        stream = Stream(1000)
        self.headers["content-length"] = str(48 * 1024**2 + 1)
        self.body = lambda request: stream
        await self.audio()
        self.assertEqual(stream.count, 0)
        self.assertFalse(self.sent)
        self.message.assert_awaited_once()

    async def test_siteimage_collection_preserves_slots(self):
        source = (Path(__file__).parents[1] / "worker_workspace_image.py").read_text(encoding="utf8")
        start = source.index("        image_items: List[")
        end = source.index("        grid_bytes = _make_midjourney_grid", start)
        branch = textwrap.indent(textwrap.dedent(source[start:end]), "    ")
        self.body = lambda request: Stream(64)
        uploads = []

        def upload(**kwargs):
            uploads.append((kwargs["prefix"], len(kwargs["payload"])))
            return kwargs["prefix"]

        with MediaFiles(follow_redirects=True) as originals:
            scope = dict(originals=originals, user_id=1,
                         image_urls=["https://example.invalid/" + c for c in "abac"],
                         _detect_image_ext_from_bytes=lambda *a, **k: "jpg",
                         _upload_midjourney_tg_asset=upload)
            exec("async def run():\n" + branch + "    return image_items, image_entries\n", scope)
            tracemalloc.start()
            try:
                items, entries = await scope["run"]()
                self.peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertLess(self.peak, 7 * 1024**2)
            self.assertEqual(self.requests, ["/a", "/b", "/c"])
            self.assertEqual(uploads, [(f"image_{i}", 4 * 1024**2) for i in range(1, 5)])
            self.assertEqual(len(entries), 4)
            self.assertEqual(len(items), 4)
            for stream, ext in items:
                stream.seek(0)
                self.assertEqual(stream.read(4), b"xxxx")
