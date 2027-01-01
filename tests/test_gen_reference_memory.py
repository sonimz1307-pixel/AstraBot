"""Run the worker's KIE branch with synthetic inputs and no external clients."""
from contextlib import ExitStack, nullcontext
import tempfile
import asyncio
import importlib.util
from pathlib import Path
import sys
import textwrap
import tracemalloc
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 ** 2


class ReferenceLifetime(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, images, videos, audios, *, failure=None):
        spec = importlib.util.spec_from_file_location("isolated_kie", ROOT / "seedance_kie.py")
        kie = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"kling_flow": Mock(KlingFlowError=type("KlingFlowError", (RuntimeError,), {}))}):
            spec.loader.exec_module(kie)

        uploaded = []
        created = []

        self.downloads = []
        self.files = []

        def open_file(**kwargs):
            stream = tempfile.TemporaryFile(**kwargs)
            self.files.append(stream)
            return stream

        async def download(fid):
            self.downloads.append(fid)
            if failure == "cancel" and len(self.downloads) == 2:
                raise asyncio.CancelledError()

            return fid.encode() * (4 * MIB), "jpg"

        async def download_stream(fid, stream):
            self.downloads.append(fid)
            if failure == "cancel" and len(self.downloads) == 2:
                raise asyncio.CancelledError()
            chunk = fid.encode() * (256 * 1024)
            for _ in range(16):
                stream.write(chunk)
            stream.seek(0)
            return 4 * MIB

        def upload(path, raw, mime):
            if failure == "upload":
                raise RuntimeError("offline")
            first = raw.read(1)
            size = 1
            while chunk := raw.read(64 * 1024):
                size += len(chunk)
            self.assertEqual(size, 4 * MIB)
            uploaded.append(first.decode())
            return "https://example.invalid/" + uploaded[-1]

        async def create(client, *, model, input_payload):
            created.append(input_payload)
            return {"data": {"taskId": "synthetic"}}

        async def wait(client, task_id):
            self.assertTrue(all(f.closed for f in self.files))
            self.retained, self.peak = tracemalloc.get_traced_memory()
            self.assertEqual(task_id, "synthetic")
            return {"data": {"result": {"resultUrls": ["https://example.invalid/out"]}}}

        kie.httpx = Mock(AsyncClient=lambda **kwargs: nullcontext(None))
        kie.upload_file_to_supabase = upload
        kie._create_task = create
        kie._wait_task = wait
        source = (ROOT / "worker_gen.py").read_text(encoding="utf8")
        start = source.index("                with ExitStack() as staged:")
        end = source.index("                url = workspace_storage_public_url(url)", start)
        branch = textwrap.indent(textwrap.dedent(source[start:end]), "    ")
        scope = dict(vars(kie), tg_download_file_bytes=download, tg_download_file_to_stream=download_stream, ExitStack=ExitStack,
                     tempfile=Mock(TemporaryFile=open_file),
                     _normalize_seedance_kie_audio_ref=lambda raw: raw,
                     image_file_ids=images, video_file_ids=videos, audio_file_ids=audios,
                     job_mode="", user_id=1, prompt="test", duration=5, aspect_ratio="16:9",
                     charge_ref_id=None, task_type="seedance-2", accepted_toapis_id=None,
                     toapis_job_id="", toapis_options={}, job={})
        async def redis_client(**kwargs):
            return Mock(set=AsyncMock(), lock=Mock(return_value=Mock(acquire=AsyncMock(return_value=True))))

        async def heartbeat(lock):
            return None

        scope.update(get_redis=redis_client, GEN_QUEUE_NAME="offline", chat_id=1,
                     _seedance_recovery_prefix=lambda: "offline:",
                     _seedance_delivery_lock_key=str, _renew_seedance_delivery_lock=heartbeat)
        exec("async def run():\n    task_id = seedance_model = None\n"
             "    recovery_key = recovery_lock = recovery_redis = recovery_heartbeat = None\n" + branch +
             "    return url, task_id\n", scope)
        tracemalloc.start()
        try:
            result = await scope["run"]()
        finally:
            tracemalloc.stop()
        self.assertEqual(result, ("https://example.invalid/out", "synthetic"))
        self.assertEqual(uploaded, [fid.strip() for fid in images + videos + audios])
        self.assertEqual(len(created), 1)
        if uploaded:
            self.assertLess(self.peak, (6 if audios else 2) * MIB)
            self.assertLess(self.retained, 2 * MIB)
        return created[0]

    async def test_frames(self):
        payload = await self.exercise(["a", "b"], [], [])
        self.assertTrue(payload["first_frame_url"].endswith("/a"))
        self.assertTrue(payload["last_frame_url"].endswith("/b"))

    async def test_omni(self):
        payload = await self.exercise(["a", "b"], ["v"], ["s"])
        self.assertTrue(payload["reference_video_urls"][0].endswith("/v"))
        self.assertTrue(payload["reference_audio_urls"][0].endswith("/s"))

    async def test_text(self):
        await self.exercise([], [], [])

    async def test_cancel_during_collection(self):
        with self.assertRaises(asyncio.CancelledError):
            await self.exercise(["a", "b"], [], [], failure="cancel")
        self.assertTrue(self.files[0].closed)

    async def test_failed_upload(self):
        with self.assertRaisesRegex(RuntimeError, "offline"):
            await self.exercise(["a"], ["v"], [], failure="upload")
        self.assertTrue(all(f.closed for f in self.files))

    async def test_duplicate_slots_keep_order_and_do_not_cross_jobs(self):
        for _ in range(2):
            payload = await self.exercise(["a", "b", " a "], ["v", "v"], ["s", "s"])
            self.assertEqual(self.downloads, ["a", "b", "v", "s"])
            self.assertEqual(len(self.files), 4)
            self.assertEqual([url[-1] for url in payload["reference_image_urls"]], ["a", "b", "a"])
            self.assertEqual(len(payload["reference_video_urls"]), 2)
            self.assertEqual(len(payload["reference_audio_urls"]), 2)

    async def test_same_id_in_different_media_types(self):
        await self.exercise(["a"], [], ["a"])
        self.assertEqual(self.downloads, ["a", "a"])

    async def test_identical_first_and_last_frame(self):
        payload = await self.exercise(["a", "a"], [], [])
        self.assertEqual(self.downloads, ["a"])
        self.assertEqual(payload["first_frame_url"], payload["last_frame_url"])

    async def test_bytes_callers_keep_their_inputs(self):
        spec = importlib.util.spec_from_file_location("bytes_kie", ROOT / "seedance_kie.py")
        kie = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"kling_flow": Mock()}):
            spec.loader.exec_module(kie)

        async def submit(*, model, input_payload, on_task_id, toapis_job_id):
            self.assertEqual(toapis_job_id, "")
            return input_payload

        kie._run_seedance_task = submit
        kie._upload_public_file = lambda uid, kind, idx, raw: raw.decode()
        images = [b"a", b"b"]
        args = dict(user_id=1, model="seedance-kie-720p", prompt="test", duration=5)
        frames = await kie.run_seedance_kie_image_to_video(**args, reference_images=images)
        self.assertEqual((frames["first_frame_url"], frames["last_frame_url"]), ("a", "b"))
        omni = await kie.run_seedance_kie_image_to_video(
            **args, reference_images=images, reference_audios=[b"s"])
        self.assertEqual(omni["reference_image_urls"], ["a", "b"])
        self.assertEqual(omni["reference_audio_urls"], ["s"])
        self.assertEqual(images, [b"a", b"b"])


class StreamingDownload(unittest.IsolatedAsyncioTestCase):
    async def exercise_download(self, failure=None):
        import ast
        import httpx
        from typing import BinaryIO

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"x" * (256 * 1024)
                if failure == "cancel":
                    raise asyncio.CancelledError()
                if failure == "network":
                    raise httpx.ReadError("offline")
                yield b"tail"

        async def handler(request):
            return httpx.Response(503 if failure == "status" else 200, stream=Body())

        async def get_path(fid):
            return "file.jpg"

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        source = ast.parse((ROOT / "worker_gen.py").read_text(encoding="utf8"))
        source.body = [node for node in source.body
                       if getattr(node, "name", "") == "tg_download_file_to_stream"]
        scope = dict(BinaryIO=BinaryIO, TG_FILE="https://offline.invalid",
                     tg_get_file_path=get_path, workspace_storage_download_url=str,
                     httpx=Mock(AsyncClient=lambda **kwargs: client))
        exec(compile(source, "stream_download", "exec"), scope)
        with tempfile.TemporaryFile(mode="w+b") as stream:
            if failure:
                error = {"cancel": asyncio.CancelledError, "network": httpx.ReadError,
                         "status": httpx.HTTPStatusError}[failure]
                with self.assertRaises(error):
                    await scope["tg_download_file_to_stream"]("a", stream)
                self.assertEqual(stream.tell(), 0)
                self.assertEqual(stream.read(), b"")
            else:
                size = await scope["tg_download_file_to_stream"]("a", stream)
                self.assertEqual(size, 256 * 1024 + 4)
                self.assertEqual(stream.tell(), 0)
                self.assertEqual(stream.read(), b"x" * (256 * 1024) + b"tail")
        self.assertTrue(client.is_closed)

    async def test_stream_success(self):
        await self.exercise_download()

    async def test_stream_network_failure(self):
        await self.exercise_download("network")

    async def test_stream_cancellation(self):
        await self.exercise_download("cancel")

    async def test_stream_http_error(self):
        await self.exercise_download("status")

