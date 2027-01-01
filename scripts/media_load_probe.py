"""Offline media load probe. Run with Python 3.11+, httpx and Pillow from repo root.

Each row runs in a fresh process. Add --baseline for the original PR base
(requires a5da7d9 in local git history). No application entrypoints are imported.
"""
import ast
import asyncio
import ctypes
from contextlib import ExitStack, nullcontext
import gc
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from typing import BinaryIO, List, Optional, Tuple, Union
from unittest.mock import AsyncMock, Mock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import media_files
from media_files import MediaFiles

MIB = 1024**2
BASE = "a5da7d9"
CLIENT = httpx.AsyncClient
TEMP = tempfile.TemporaryFile


def rss():
    """Current and kernel-recorded peak resident bytes (Windows or Linux)."""
    if os.name == "nt":
        from ctypes import wintypes as w
        class Counters(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("faults", w.DWORD),
                        ("peak", ctypes.c_size_t), ("current", ctypes.c_size_t),
                        ("rest", ctypes.c_size_t * 6)]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
                w.HANDLE(-1), ctypes.byref(counters), counters.cb):
            raise ctypes.WinError()
        return counters.current, counters.peak
    lines = Path("/proc/self/status").read_text().splitlines()
    return tuple(int(next(s for s in lines if s.startswith(k)).split()[1]) * 1024
                 for k in ("VmRSS:", "VmHWM:"))


def allocated(f):
    if os.name != "nt":
        return os.fstat(f.fileno()).st_blocks * 512
    import msvcrt
    buf = ctypes.create_string_buffer(24)
    if not ctypes.windll.kernel32.GetFileInformationByHandleEx(
            ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), 1,
            ctypes.byref(buf), len(buf)):
        raise ctypes.WinError()
    return int.from_bytes(buf.raw[:8], "little")


class Synthetic(httpx.AsyncByteStream):
    def __init__(self, size, header=b""):
        self.size, self.header = size, header

    async def __aiter__(self):
        if self.header:
            yield self.header
        for _ in range(self.size * 16):
            await asyncio.sleep(0)
            yield b"x" * 65536


class Transport(httpx.AsyncBaseTransport):
    def __init__(self, probe):
        self.probe = probe

    async def handle_async_request(self, request):
        if request.method == "GET":
            self.probe.gets += 1
            if self.probe.kind == "gallery":
                stream = Synthetic(6, b"P6\n2048 1024\n255\n")
            else:
                stream = Synthetic(32 if self.probe.kind == "video" else 4)
            return httpx.Response(200, stream=stream)
        if "multipart" not in request.headers["content-type"]:
            return httpx.Response(400, json={"ok": False})
        await self.probe.checkpoint()
        size = 0
        async for part in request.stream:
            size += len(part)
            await asyncio.sleep(0)
        assert 32 * MIB <= size < 32 * MIB + 4096
        self.probe.sent += 1
        return httpx.Response(200, json={"ok": True})


class Injected(Exception):
    pass


class Probe:
    def __init__(self, kind, n, outcome, folder):
        self.kind, self.n, self.outcome, self.folder = kind, n, outcome, folder
        self.barrier = asyncio.Barrier(n)
        self.files = []
        self.gets = self.sent = self.disk = self.handles = 0
        self.transport = Transport(self)

    def open(self, **kw):
        f = TEMP(dir=self.folder, **kw)
        self.files.append(f)
        return f

    def client(self, **kw):
        return CLIENT(transport=self.transport, **kw)

    async def checkpoint(self):
        # All files grow monotonically up to this point. Keep every job alive
        # while measuring, including files unlinked by TemporaryFile on Linux.
        if await self.barrier.wait() == 0:
            live = [f for f in self.files if not f.closed]
            for f in live:
                f.flush()
            self.logical = sum(os.fstat(f.fileno()).st_size for f in live)
            self.disk = max(self.disk, sum(allocated(f) for f in live))
            self.handles = max(self.handles, len(live))
        await self.barrier.wait()
        if self.outcome == "error":
            raise Injected()
        if self.outcome == "cancel":
            asyncio.current_task().cancel()
            await asyncio.sleep(0)

    def source(self, name):
        if self.kind == "base":
            return subprocess.check_output(
                ["git", "show", BASE + ":" + name], cwd=ROOT).decode()
        return (ROOT / name).read_text(encoding="utf8")

    def seed(self):
        kie = {"__name__": "offline_kie"}
        with patch.dict(sys.modules, {"kling_flow": Mock()}):
            exec(compile(self.source("seedance_kie.py"), "seedance_kie.py", "exec"), kie)

        async def download(fid):
            async with self.client() as client:
                response = await client.get("https://offline.invalid/" + fid)
                return response.content, "jpg"

        async def download_stream(fid, stream):
            size = 0
            async with self.client() as client:
                async with client.stream("GET", "https://offline.invalid/" + fid) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes(chunk_size=256 * 1024):
                        stream.write(chunk)
                        size += len(chunk)
            stream.seek(0)
            return size

        async def create(*args, **kw):
            await self.checkpoint()
            return {"data": {"taskId": "test"}}

        async def wait(*args):
            await asyncio.sleep(0)
            return {"data": {"result": {"resultUrls": ["https://offline.invalid/out"]}}}

        def upload(path, payload, mime):
            if not isinstance(payload, bytes):
                while payload.read(64 * 1024):
                    pass
            return "https://offline.invalid/ref"

        kie.update(httpx=Mock(AsyncClient=lambda **kw: nullcontext(None)),
                   upload_bytes_to_supabase=upload, upload_file_to_supabase=upload,
                   _create_task=create, _wait_task=wait)
        source = self.source("worker_gen.py")
        marker = "reference_images: list[bytes] = []" if self.kind == "base" else "with ExitStack() as staged:"
        start = source.index("                " + marker)
        end = source.index("                url = workspace_storage_public_url(url)", start)
        branch = textwrap.indent(textwrap.dedent(source[start:end]), "    ")
        scope = dict(kie, tg_download_file_bytes=download, tg_download_file_to_stream=download_stream, ExitStack=ExitStack,
                     tempfile=Mock(TemporaryFile=self.open), image_file_ids=["a", "b", "c"],
                     video_file_ids=["v"], audio_file_ids=[], job_mode="omni_reference",
                     user_id=1, prompt="test", duration=5, aspect_ratio="16:9",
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
             "    assert task_id == 'test' and url.endswith('/out')\n", scope)
        return scope["run"]

    def gallery(self):
        source = self.source("worker_workspace_image.py")
        start = source.index("        image_items: List[")
        end = source.index("        grid_bytes = _make_midjourney_grid", start)
        tree = ast.parse(source)
        tree.body = [f for f in tree.body if getattr(f, "name", "") == "_make_midjourney_grid"]
        scope = dict(globals(), checkpoint=self.checkpoint, user_id=1,
                     image_urls=["https://offline.invalid/" + c for c in "abac"],
                     _detect_image_ext_from_bytes=lambda *a, **k: "ppm",
                     _upload_midjourney_tg_asset=lambda **kw: "offline")
        exec(compile(tree, "grid", "exec"), scope)
        exec("async def run():\n    with MediaFiles(follow_redirects=True) as originals:\n"
             + source[start:end] + "        await checkpoint()\n"
             + "        assert _make_midjourney_grid(image_items)[:2] == bytes([255,216])\n", scope)
        return scope["run"]

    def originals(self):
        source = self.source("main.py")
        start = source.index('            if action == "download_all":',
                             source.index('filename=f"midjourney_{index + 1}'))
        end = source.index('            if action == "prompt":', start)
        branch = textwrap.indent(textwrap.dedent(source[start:end]), "    ")

        async def send(chat_id, data, **kw):
            if kw["filename"] == "midjourney_4.jpg":
                await self.checkpoint()
            size = 0
            while chunk := data.read(65536):
                size += len(chunk)
                await asyncio.sleep(0)
            assert size == 4 * MIB
            self.sent += 1

        async def message(*args):
            if "Ошибка" in str(args):
                raise Injected()

        scope = dict(action="download_all", chat_id=1, tg_send_message=message,
                     session={"images": [{"url": "https://offline.invalid/" + c} for c in "abac"]},
                     MediaFiles=MediaFiles, tg_send_document_bytes=send)
        exec("async def run():\n" + branch, scope)

        async def run():
            result = await scope["run"]()
            assert result == {"ok": True}

        return run

    def video(self):
        tree = ast.parse(self.source("worker_gen.py"))
        tree.body = [f for f in tree.body if getattr(f, "name", "") in
                     {"tg_send_video_from_url", "tg_send_video_bytes"}]

        async def fallback(*args):
            raise Injected()

        scope = dict(globals(), TG_API="https://offline.invalid", tg_send_message=fallback,
                     tempfile=Mock(TemporaryFile=self.open), workspace_storage_download_url=str)
        exec(compile(tree, "video", "exec"), scope)
        return lambda: scope["tg_send_video_from_url"](1, "https://offline.invalid/video")

    async def run(self, waves=1):
        job = {"gallery": self.gallery, "video": self.video,
               "originals": self.originals}.get(self.kind, self.seed)()
        gc.collect()
        before, initial_peak = rss()
        endings = []
        for _ in range(waves):
            self.files.clear()
            self.gets = self.sent = 0
            with patch.object(httpx, "AsyncClient", self.client), patch.object(media_files, "TemporaryFile", self.open):
                results = await asyncio.wait_for(asyncio.gather(
                    *(job() for _ in range(self.n)), return_exceptions=True), 60)
            expected = {"ok": type(None), "error": Injected, "cancel": asyncio.CancelledError}[self.outcome]
            assert all(isinstance(r, expected) for r in results), results
            assert self.gets == self.n * {"video": 1, "gallery": 3, "originals": 3}.get(self.kind, 4)
            assert self.handles == self.n * {"base": 0, "seed": 4, "gallery": 3, "originals": 3, "video": 1}[self.kind]
            if self.kind == "video" and self.outcome == "ok":
                assert self.sent == self.n
            if self.kind == "originals" and self.outcome == "ok":
                assert self.sent == 4 * self.n
            assert all(f.closed for f in self.files) and not list(Path(self.folder).iterdir())
            endings.append(round(rss()[0] / MIB, 2))
        after, peak = rss()
        # Count only already materialized synthetic response bodies. GC enumeration
        # and forced collection run AFTER both high-water and final RSS readings.
        bodies = sum(len(vars(obj).get("_content", b"")) for obj in gc.get_objects()
                     if type(obj) is httpx.Response)
        gc.collect()  # Diagnostic only, never between waves.
        post_gc = rss()[0]
        return dict(case=self.kind, jobs=self.n, outcome=self.outcome, gets_per_wave=self.gets,
                    open_peak=self.handles, remaining=0, wave_end=endings,
                    **{k: round(v / MIB, 2) for k, v in dict(
                        rss_start=before, prior_peak=initial_peak, rss_peak=peak,
                        rss_end=after, post_gc=post_gc, response_mib_at_end=bodies, logical=self.logical, allocated_at_barrier=self.disk).items()})


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so load assertions are active")
    if "--child" in sys.argv:
        _, _, kind, n, outcome, *extra = sys.argv
        with tempfile.TemporaryDirectory(prefix="media-probe-") as folder:
            print(json.dumps(asyncio.run(Probe(kind, int(n), outcome, folder).run(int(extra[0]) if extra else 1))))
    else:
        kinds = ["seed", "gallery", "originals", "video"]
        if "--baseline" in sys.argv:
            kinds.insert(0, "base")
        for kind in kinds:
            cases = [(n, "ok") for n in (1, 3, 5)]
            if kind != "base":
                cases.extend([(5, "error"), (5, "cancel")])
            if "--waves" in sys.argv and kind in ("base", "seed"):
                for waves in (5, 20):
                    subprocess.run([sys.executable, "-B", __file__, "--child", kind, "5", "ok", str(waves)], check=True)
            for n, outcome in cases:
                subprocess.run([sys.executable, "-B", __file__, "--child", kind, str(n), outcome], check=True)
