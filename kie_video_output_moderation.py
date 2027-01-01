"""Review completed KIE videos with a denser second pass for borderline detections."""

import asyncio
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from video_moderation import _detector

_SERVICES = {"srv-d6hmc7f5r7bs73f0d7m0", "srv-daheg4u7bikc73fj52e0", "srv-d91md7m7r5hc738jih60"}
_CLASSES = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED"}
_REVIEW_THRESHOLD = 0.65
_SINGLE_FRAME_THRESHOLD = 0.80
_MAX_BYTES = 200 * 1024 * 1024
_MAX_FRAMES = 602
_REVIEW_SLOT = asyncio.Semaphore(1)


@dataclass(frozen=True)
class KieVideoDecision:
    outcome: str
    seconds: float | None = None
    digest: str = ""


def enabled():
    return (
        os.getenv("RENDER_SERVICE_ID") in _SERVICES
        and os.getenv("NABEX_KIE_RECOVERY_MODERATION", "1") == "1"
        and urlsplit(os.getenv("SUPABASE_URL", "")).hostname not in {
            None, "hdvxbqublximmgbmmybl.supabase.co",
        }
    )


def _toapis_output_key(url):
    from queue_redis import _queue_key

    return _queue_key("toapis:completed-video:" + sha256(url.encode("utf-8")).hexdigest())


async def remember_toapis_output(url):
    """Record media returned by an authenticated successful ToAPIs task."""
    if enabled():
        from queue_redis import get_redis

        redis = await get_redis()
        await redis.set(_toapis_output_key(url), "1", ex=7 * 24 * 3600)


async def is_toapis_output(url):
    if not enabled() or not url:
        return False
    from queue_redis import get_redis

    redis = await get_redis()
    return bool(await redis.exists(_toapis_output_key(url)))


def _kie_samples(path, directory, *, start=None):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        from imageio_ffmpeg import get_ffmpeg_exe

        ffmpeg = get_ffmpeg_exe()
    dense = start is not None
    rate = 10 if dense else 2
    position = ["-ss", str(start)] if dense else []
    limit = ["-t", "3"] if dense else []
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
         "-protocol_whitelist", "file", "-f", "mov", *position, "-i", str(path), *limit,
         "-map", "0:v:0", "-an", "-sn", "-dn",
         "-vf", f"fps={rate}:start_time=0,scale=512:512:force_original_aspect_ratio=decrease",
         "-frames:v", str(_MAX_FRAMES), str(directory / "frame-%04d.jpg")],
        check=True, timeout=90, capture_output=True,
    )
    frames = sorted(directory.glob("frame-*.jpg"))
    if not frames or len(frames) >= _MAX_FRAMES:
        raise ValueError("Unsupported finished video duration")
    detector = _detector()
    return [
        max((float(hit["score"]) for hit in detector.detect(str(frame))
             if hit["class"] in _CLASSES), default=0.0)
        for frame in frames
    ]


def _kie_initial_decision(scores):
    suspects = []
    for index, score in enumerate(scores):
        if score >= _SINGLE_FRAME_THRESHOLD:
            return KieVideoDecision("rejected", index / 2), suspects
        if score >= _REVIEW_THRESHOLD:
            suspects.append(index / 2)
    if suspects:
        return KieVideoDecision("borderline", suspects[0]), suspects
    return KieVideoDecision("approved"), suspects


def _kie_followup_decision(scores, first, start, suspects):
    consecutive = 0
    any_signal = False
    for index, score in enumerate(scores):
        if score >= _REVIEW_THRESHOLD:
            any_signal = True
            consecutive += 1
            if consecutive >= 3 or score >= _SINGLE_FRAME_THRESHOLD:
                return KieVideoDecision("rejected", round(start + index / 10, 1))
        else:
            consecutive = 0
    outside_window = any(t < start or t >= start + 3 for t in suspects)
    if any_signal or outside_window:
        return KieVideoDecision("manual", first.seconds)
    return KieVideoDecision("approved")


async def _fetch_kie_file(url, path):
    parsed = urlsplit(url)
    storage_host = urlsplit(os.getenv("SUPABASE_URL", "")).hostname
    trusted_storage = storage_host and parsed.hostname == storage_host and parsed.path.startswith("/storage/v1/object/")
    trusted = trusted_storage or parsed.hostname in {"tempfile.aiquickdraw.com", "files.kie.ai"}
    allowed_hosts = set(os.getenv("NABEX_MODERATION_MEDIA_HOSTS", "").lower().split())
    if ((not trusted and parsed.hostname not in allowed_hosts) or parsed.scheme != "https"
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError("Unrecognized KIE output source")
    digest = sha256()
    size = 0
    async with asyncio.timeout(75), httpx.AsyncClient(timeout=20, trust_env=False) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            with path.open("wb") as file:
                async for chunk in response.aiter_bytes(524288):
                    size += len(chunk)
                    if size > _MAX_BYTES:
                        raise ValueError("Finished video exceeds the moderation limit")
                    digest.update(chunk)
                    file.write(chunk)
    if not size:
        raise ValueError("Empty KIE output")
    return digest.hexdigest()


async def review_kie_output(url, on_checking):
    """Review the original completed KIE file and its neighboring samples."""
    if not enabled():
        raise RuntimeError("KIE output moderation is unavailable")
    with TemporaryDirectory(prefix="nabex-kie-review-") as tmp:
        directory = Path(tmp)
        path = directory / "result.mp4"
        digest = await _fetch_kie_file(url, path)
        async with _REVIEW_SLOT:
            coarse = directory / "coarse"
            coarse.mkdir()
            decision, suspects = _kie_initial_decision(await _run_kie_samples(path, coarse))
            if decision.outcome != "borderline":
                return KieVideoDecision(decision.outcome, decision.seconds, digest)
            await on_checking(decision.seconds)
            start = max(0.0, decision.seconds - 1.0)
            dense = directory / "dense"
            dense.mkdir()
            final = _kie_followup_decision(
                await _run_kie_samples(path, dense, start=start), decision, start, suspects,
            )
            return KieVideoDecision(final.outcome, final.seconds, digest)


async def _run_kie_samples(path, directory, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(_kie_samples, path, directory, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise


async def verify_kie_output(url, digest):
    """Check that a manually approved file matches the file held for review."""
    with TemporaryDirectory(prefix="nabex-kie-check-") as tmp:
        return await _fetch_kie_file(url, Path(tmp) / "result.mp4") == digest


