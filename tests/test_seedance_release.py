import ast
import asyncio
import tracemalloc
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def offline_runner(size, waiting):
    # Compile only the Omni branch and provider function. No application startup.
    provider = ast.parse((ROOT / "seedance_kie.py").read_text(encoding="utf8"))
    worker = ast.parse((ROOT / "worker_gen.py").read_text(encoding="utf8"))
    omni = next(n for n in provider.body if getattr(n, "name", "") == "run_seedance_kie_omni_reference")
    branch = next(n for n in ast.walk(worker) if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "job_mode == 'omni_reference' or reference_videos or reference_audios")
    wrapper = ast.parse("""
async def run():
    reference_images, reference_audios = [], []
    reference_videos = [bytes(size) for _ in range(3)]
""").body[0]
    wrapper.body.extend(branch.body)
    wrapper.body.append(ast.parse("return url").body[0])
    scope = dict(size=size, user_id=1, seedance_model="offline", prompt="test",
                 duration=5, aspect_ratio="16:9", _remember_seedance_kie_task_id=None,
                 normalize_seedance_kie_model=str, _max_prompt_audio_ref_index=lambda _: 0,
                 _base_input_payload=lambda **kw: {}, SEEDANCE_KIE_MAX_AUDIO_REFS=3,
                 SEEDANCE_KIE_MAX_VIDEO_REFS=3, SEEDANCE_KIE_MAX_IMAGE_REFS=7,
                 SEEDANCE_KIE_MAX_TOTAL_OMNI_REFS=12)

    async def upload(uid, refs, kind, **kw):
        assert all(len(item) == size for item in refs)
        return [f"{kind}-{idx}" for idx in range(len(refs))]

    scope.update(_upload_files=upload, _run_seedance_task=waiting)
    module = ast.Module([ast.parse("from __future__ import annotations").body[0], omni, wrapper], [])
    exec(compile(module, "offline", "exec"), scope)
    return scope["run"]


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_raw_buffers_at_poll(self):
        async def waiting(**kwargs):
            self.assertEqual(kwargs["input_payload"]["reference_video_urls"],
                             ["video-0", "video-1", "video-2"])
            return tracemalloc.get_traced_memory()[0] - baseline

        run = offline_runner(1024**2, waiting)
        owned = not tracemalloc.is_tracing()
        if owned:
            tracemalloc.start()
        try:
            baseline = tracemalloc.get_traced_memory()[0]
            self.assertLess(await run(), 512 * 1024)
        finally:
            if owned:
                tracemalloc.stop()
