"""Review finished videos before publication on the isolated staging services."""

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx


_STAGING_SERVICES = {"srv-d8md6pjtqb8s73bugts0", "srv-d8m6vjjsq97s73a41fhg"}
_STAGING_STORAGE = "hdvxbqublximmgbmmybl.supabase.co"
_STAGING_API = "nabex-backend-stage.onrender.com"
_PROVIDER_MEDIA = {"files.toapis.com", "files.toapis.xyz", "files2.toapis.xyz"}
_CLASSES = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED"}
_REVIEW_THRESHOLD = 0.65
_SINGLE_FRAME_THRESHOLD = 0.80
_CONFIRM_WINDOW_SAMPLES = 2  # One second at the two-frame-per-second review rate.
_MAX_BYTES = 200 * 1024 * 1024
_MAX_FRAMES = 602
_REVIEW_SLOT = asyncio.Semaphore(1)


class VideoOutputRejected(RuntimeError):
    """The finished file must not become visible or be sent."""


@dataclass(frozen=True)
class KieVideoDecision:
    outcome: str
    seconds: float | None = None
    digest: str = ""


def enabled():
    return (
        os.getenv("RENDER_SERVICE_ID") in _STAGING_SERVICES
        and os.getenv("SUPABASE_URL", "").rstrip("/") == "https://" + _STAGING_STORAGE
    )


def _toapis_output_key(url):
    from queue_redis import _queue_key

    return _queue_key("toapis:completed-video:" + sha256(url.encode("utf-8")).hexdigest())


async def remember_toapis_output(url):
    """Record media obtained from an authenticated, completed ToAPIs task."""
    if not enabled():
        return
    from queue_redis import get_redis

    redis = await get_redis()
    await redis.set(_toapis_output_key(url), "1", ex=7 * 24 * 3600)


async def _is_toapis_output(url):
    from queue_redis import get_redis

    redis = await get_redis()
    return bool(await redis.exists(_toapis_output_key(url)))


@lru_cache(maxsize=1)
def _detector():
    import cv2
    from nudenet import NudeDetector

    cv2.setNumThreads(1)
    return NudeDetector()


def _check_frames(path, frames):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        from imageio_ffmpeg import get_ffmpeg_exe

        ffmpeg = get_ffmpeg_exe()
    if not 0 < Path(path).stat().st_size <= _MAX_BYTES:
        raise ValueError("Unsupported finished video size")
    subprocess.run(
        [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
         "-protocol_whitelist", "file", "-f", "mov", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
         "-vf", "fps=2:start_time=0,scale=512:512:force_original_aspect_ratio=decrease",
         "-frames:v", str(_MAX_FRAMES), str(frames / "frame-%04d.jpg")],
        check=True, timeout=90, capture_output=True,
    )
    samples = sorted(frames.glob("frame-*.jpg"))
    if not samples or len(samples) >= _MAX_FRAMES:
        raise ValueError("Unsupported finished video duration")
    detector = _detector()
    last_borderline_sample = None
    for index, frame in enumerate(samples):
        exposure = max(
            (float(finding["score"]) for finding in detector.detect(str(frame))
             if finding["class"] in _CLASSES),
            default=0.0,
        )
        if exposure < _REVIEW_THRESHOLD:
            continue
        confirmed = (
            last_borderline_sample is not None
            and index - last_borderline_sample <= _CONFIRM_WINDOW_SAMPLES
        )
        if exposure >= _SINGLE_FRAME_THRESHOLD or confirmed:
            raise VideoOutputRejected("Проверка NABEX остановила отправку: видны половые органы.")
        last_borderline_sample = index


async def _review(path, frames):
    async with _REVIEW_SLOT:
        review = asyncio.create_task(asyncio.to_thread(_check_frames, path, frames))
        try:
            await asyncio.shield(review)
        except asyncio.CancelledError:
            try:
                await review
            finally:
                raise


async def review_file(path):
    if not enabled():
        return
    try:
        with TemporaryDirectory(prefix="nabex-stage-video-frames-") as directory:
            await _review(Path(path), Path(directory))
    except VideoOutputRejected:
        raise
    except Exception as exc:
        raise VideoOutputRejected("Проверка готового видео NABEX недоступна.") from exc


async def review_bytes(content):
    if not enabled():
        return
    if not 0 < len(content) <= _MAX_BYTES:
        raise VideoOutputRejected("Проверка готового видео NABEX недоступна.")
    with TemporaryDirectory(prefix="nabex-stage-video-input-") as directory:
        path = Path(directory) / "result.mp4"
        await asyncio.to_thread(path.write_bytes, content)
        await review_file(path)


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
    is_stage_file = (
        parsed.hostname == _STAGING_STORAGE and parsed.path.startswith("/storage/v1/object/")
    ) or (parsed.hostname == _STAGING_API and parsed.path.startswith("/staging/fixtures/"))
    trusted = is_stage_file or parsed.hostname in {"tempfile.aiquickdraw.com", "files.kie.ai"}
    allowed_media_hosts = set(os.getenv("NABEX_MODERATION_MEDIA_HOSTS", "").lower().split())
    if ((not trusted and parsed.hostname not in allowed_media_hosts)
            or parsed.scheme != "https" or parsed.username or parsed.port not in (None, 443)):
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
        raise RuntimeError("Staging KIE moderation is unavailable")
    with TemporaryDirectory(prefix="nabex-stage-kie-review-") as tmp:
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
    with TemporaryDirectory(prefix="nabex-stage-kie-check-") as tmp:
        return await _fetch_kie_file(url, Path(tmp) / "result.mp4") == digest


async def review_url(url):
    if not enabled() or await _is_toapis_output(url):
        return
    try:
        parsed = urlsplit(url)
        trusted = parsed.hostname in _PROVIDER_MEDIA or (
            parsed.hostname == _STAGING_STORAGE and parsed.path.startswith("/storage/v1/object/")
        ) or (
            parsed.hostname == _STAGING_API and (
                parsed.path.startswith("/staging/fixtures/")
                or parsed.path.startswith("/api/workspace/video/staging-magi-export/")
            )
        )
        if not trusted or parsed.scheme != "https" or parsed.username or parsed.port not in (None, 443):
            raise ValueError("Unrecognized staging output source")
        with TemporaryDirectory(prefix="nabex-stage-video-source-") as directory:
            path = Path(directory) / "result.mp4"
            size = 0
            async with asyncio.timeout(75), httpx.AsyncClient(timeout=20, trust_env=False) as client:
                async with client.stream("GET", url) as response:
                    response.raise_for_status()
                    with path.open("wb") as file:
                        async for chunk in response.aiter_bytes(524288):
                            size += len(chunk)
                            if size > _MAX_BYTES:
                                raise ValueError("Finished video exceeds the moderation limit")
                            file.write(chunk)
            await review_file(path)
    except VideoOutputRejected:
        raise
    except Exception as exc:
        raise VideoOutputRejected("Проверка готового видео NABEX недоступна.") from exc
