"""Shared, opt-in moderation for generated video and its visual references."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
import unicodedata
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx


class VideoModerationDenied(RuntimeError):
    """Generation or delivery must stop because moderation did not approve it."""


_DENIED = "Проверка NABEX отклонила содержимое. Измените описание или референсы."
_PROMPT_DENIED = "Проверка NABEX отклонила запрос: откровенный сексуальный контент. Измените описание."
_VISUAL_DENIED = "Проверка NABEX отклонила материал: обнаружена явные признаки порнографии. Измените описание или референсы."
_UNAVAILABLE = "Проверка содержимого NABEX недоступна. Задача остановлена."
_LOCAL_PORN = re.compile(
    r"\b(?:porn(?:ographic)?\s+(?:video|film|scene|clip)|"
    r"explicit\s+sex(?:ual)?\s+(?:scene|act|video)|"
    r"откровенн\w*\s+секс\w*\s+(?:сцен\w*|акт\w*)|"
    r"порнографическ\w*\s+(?:видео|сцен\w*|ролик\w*|фильм\w*)|"
    r"порно[ -]?(?:видео|сцен\w*|ролик\w*|фильм\w*))\b",
    re.I,
)
_NEGATED_EXPLICIT = re.compile(r"(?:\bwithout|\bno|\bavoid|\bбез|\bникаких)\s+(?:(?:an?|any)\s+)?$", re.I)
_EXPLICIT_VIDEO_SCORE = 0.88
_EXPLICIT_STILL_SCORE = 0.85
_EXPLICIT_CLASS_INDICES = (1, 3)  # hentai, porn
_EXPOSED_GENITALIA_CLASSES = {"FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED"}
_EXPOSED_GENITALIA_SCORE = 0.65
_TELEGRAM_SEEDANCE25_SINGLE_FRAME_SCORE = 0.80
_TELEGRAM_SEEDANCE25_CONFIRM_WINDOW_SAMPLES = 2  # One second at the output review sampling rate.
_TELEGRAM_SEEDANCE25 = ContextVar("telegram_seedance25", default=False)
_OUTPUT_DETECTOR_LOCK = Lock()
_OUTPUT_SERVICES = {
    "srv-d5mu86lactks73c42bj0",  # Workspace API
    "srv-d6hmc7f5r7bs73f0d7m0",  # generation worker
    "srv-d6s556cr85hc738nk16g",  # Redactor
    "srv-d6ca3dbh46gs738an3cg",  # SwitchX
    "srv-d741t55actks7387obm0",  # site media
    "srv-d91md7m7r5hc738jih60",  # Telegram update worker
    "srv-daheg4u7bikc73fj52e0",  # Workshop archive worker
}
_MEDIA_HOSTS = {
    "files.toapis.com", "files.toapis.xyz", "files2.toapis.xyz", "storage.nabex.ru",
    "tempfile.aiquickdraw.com", "media.pixverse.ai", "replicate.delivery",
}
_MAX_BYTES = 200 * 1024 * 1024
# Two samples per second with a hard cap. Files beyond the cap are rejected.
_MAX_FRAMES = 602


def enabled() -> bool:
    return all_models_enabled() or os.getenv("NABEX_SEEDANCE25_MODERATION_ENABLED") == "1"


def all_models_enabled() -> bool:
    return os.getenv("NABEX_VIDEO_MODERATION_ENABLED") == "1"


def video_outputs_enabled() -> bool:
    return all_models_enabled() or os.getenv("RENDER_SERVICE_ID") in _OUTPUT_SERVICES


@contextmanager
def seedance25_result_policy(*, telegram: bool):
    token = _TELEGRAM_SEEDANCE25.set(telegram)
    try:
        yield
    finally:
        _TELEGRAM_SEEDANCE25.reset(token)


def seedance25_exposed_genitalia_only() -> bool:
    return video_outputs_enabled() or (enabled() and _TELEGRAM_SEEDANCE25.get())


async def review_prompt(prompt: str) -> None:
    text = unicodedata.normalize("NFKC", prompt).strip()
    if not text:
        return
    mode = os.getenv("NABEX_MODERATION_TEXT_MODE", "local_rules").strip().lower()
    if mode == "local_rules":
        if any(not _NEGATED_EXPLICIT.search(text[:match.start()]) for match in _LOCAL_PORN.finditer(text)):
            raise VideoModerationDenied(_PROMPT_DENIED)
        return
    if mode != "openai":
        raise VideoModerationDenied(_UNAVAILABLE)
    key = os.getenv("NABEX_MODERATION_OPENAI_KEY", "").strip()
    if not key:
        raise VideoModerationDenied(_UNAVAILABLE)
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            response = await client.post(
                "https://api.openai.com/v1/moderations",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": "omni-moderation-latest", "input": text},
            )
            response.raise_for_status()
            result, = response.json()["results"]
            categories = result["categories"]
            flags = (categories["sexual"], categories["sexual/minors"])
            if not all(type(flag) is bool for flag in flags):
                raise ValueError("Invalid moderation categories")
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc
    if any(flags):
        raise VideoModerationDenied(_DENIED)


@lru_cache(maxsize=1)
def _detector():
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    model = Path(__file__).with_name("moderation_models") / "nsfw.onnx"
    return onnxruntime.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])


def _explicit_score(detector, image_path: Path) -> float:
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(image_path) as source:
        frame = ImageOps.fit(source.convert("RGB"), (224, 224))
        image = np.asarray(frame, dtype=np.float32)[None, ...] / np.float32(255.0)
    scores = detector.run(["Identity"], {"input": image})[0][0]
    return float(max(scores[index] for index in _EXPLICIT_CLASS_INDICES))


@lru_cache(maxsize=1)
def _exposed_genitalia_detector():
    from nudenet import NudeDetector

    return NudeDetector()


def _exposed_genitalia_score(detector, frame: Path) -> float:
    return max(
        (float(finding["score"]) for finding in detector.detect(str(frame))
         if finding["class"] in _EXPOSED_GENITALIA_CLASSES),
        default=0.0,
    )


def _has_exposed_genitalia(detector, frame: Path) -> bool:
    return _exposed_genitalia_score(detector, frame) >= _EXPOSED_GENITALIA_SCORE


def _has_confirmed_telegram_seedance25_exposure(detector, frames) -> bool:
    last_borderline_sample = None
    for index, frame in enumerate(frames):
        exposure = _exposed_genitalia_score(detector, frame)
        if exposure < _EXPOSED_GENITALIA_SCORE:
            continue
        confirmed = (
            last_borderline_sample is not None
            and index - last_borderline_sample <= _TELEGRAM_SEEDANCE25_CONFIRM_WINDOW_SAMPLES
        )
        if exposure >= _TELEGRAM_SEEDANCE25_SINGLE_FRAME_SCORE or confirmed:
            return True
        last_borderline_sample = index
    return False


def _ffmpeg() -> str:
    executable = shutil.which("ffmpeg")
    if executable:
        return executable
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


def _review_frames(path: Path, directory: Path, *, video: bool, exposed_genitalia_only: bool = False) -> None:
    if video:
        subprocess.run(
            [_ffmpeg(), "-nostdin", "-v", "error", "-threads", "1", "-filter_threads", "1",
             "-protocol_whitelist", "file",
             "-f", "mov", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
             "-vf", "fps=2:start_time=0,scale=512:512:force_original_aspect_ratio=decrease",
             "-frames:v", str(_MAX_FRAMES), str(directory / "frame-%04d.jpg")],
            timeout=90, check=True, capture_output=True,
        )
        frames = sorted(directory.glob("frame-*.jpg"))
        if not frames or len(frames) >= _MAX_FRAMES:
            raise VideoModerationDenied(_UNAVAILABLE)
    else:
        frames = [path]
    if exposed_genitalia_only:
        try:
            with _OUTPUT_DETECTOR_LOCK:
                detector = _exposed_genitalia_detector()
                if video and _TELEGRAM_SEEDANCE25.get():
                    exposed = _has_confirmed_telegram_seedance25_exposure(detector, frames)
                else:
                    exposed = any(_has_exposed_genitalia(detector, frame) for frame in frames)
        except Exception as exc:
            raise VideoModerationDenied(_UNAVAILABLE) from exc
        if exposed:
            raise VideoModerationDenied(
                "Проверка NABEX отклонила видео: обнаружены признаки видимых половых органов."
            )
        return
    detector = _detector()
    if len(frames) == 1:
        if _explicit_score(detector, frames[0]) >= _EXPLICIT_STILL_SCORE:
            raise VideoModerationDenied(_VISUAL_DENIED)
        return
    previous_explicit = False
    for frame in frames:
        explicit = _explicit_score(detector, frame) >= _EXPLICIT_VIDEO_SCORE
        if explicit and previous_explicit:
            raise VideoModerationDenied(_VISUAL_DENIED)
        previous_explicit = explicit


async def review_media(url: str, *, video: bool, exposed_genitalia_only: bool = False) -> None:
    try:
        source = urlsplit(url)
        extra_hosts = set(os.getenv("NABEX_MODERATION_MEDIA_HOSTS", "").lower().split())
        if (source.scheme != "https" or source.hostname not in _MEDIA_HOSTS | extra_hosts
                or source.username is not None or source.port not in (None, 443)):
            raise VideoModerationDenied(_UNAVAILABLE)
        with TemporaryDirectory(prefix="nabex-moderation-") as tmp:
            directory = Path(tmp)
            path = directory / ("source.mp4" if video else "source.img")
            async with asyncio.timeout(75):
                async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                    async with client.stream("GET", url) as response:
                        response.raise_for_status()
                        size = 0
                        with path.open("wb") as handle:
                            async for chunk in response.aiter_bytes():
                                size += len(chunk)
                                if size > _MAX_BYTES:
                                    raise VideoModerationDenied(_UNAVAILABLE)
                                handle.write(chunk)
            await asyncio.to_thread(
                _review_frames, path, directory, video=video,
                exposed_genitalia_only=exposed_genitalia_only,
            )
    except VideoModerationDenied:
        raise
    except (httpx.HTTPError, OSError, ValueError, ImportError, RuntimeError,
            subprocess.SubprocessError, TimeoutError) as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc


async def _check_runtime() -> None:
    try:
        _ffmpeg()
        await asyncio.to_thread(_detector)
    except (ImportError, OSError, RuntimeError) as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc


async def review_local_file(path: str, *, video: bool, exposed_genitalia_only: bool = False) -> None:
    active = video_outputs_enabled() if exposed_genitalia_only else all_models_enabled()
    if not active:
        return
    try:
        with TemporaryDirectory(prefix="nabex-moderation-") as tmp:
            if exposed_genitalia_only:
                await asyncio.to_thread(_review_frames, Path(path), Path(tmp), video=True,
                                        exposed_genitalia_only=True)
            else:
                await asyncio.to_thread(_review_frames, Path(path), Path(tmp), video=video)
    except VideoModerationDenied:
        raise
    except Exception as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc


async def review_bytes(raw: bytes, *, video: bool) -> None:
    if not all_models_enabled() or not raw:
        return
    if len(raw) > _MAX_BYTES:
        raise VideoModerationDenied(_UNAVAILABLE)
    try:
        with TemporaryDirectory(prefix="nabex-moderation-source-") as tmp:
            path = Path(tmp) / ("source.mp4" if video else "source.img")
            await asyncio.to_thread(path.write_bytes, raw)
            await review_local_file(str(path), video=video)
    except OSError as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc


async def review_output_file(path: str) -> None:
    await review_local_file(path, video=True, exposed_genitalia_only=True)


async def review_output_bytes(raw: bytes) -> None:
    if not video_outputs_enabled() or not raw:
        return
    if len(raw) > _MAX_BYTES:
        raise VideoModerationDenied(_UNAVAILABLE)
    try:
        with TemporaryDirectory(prefix="nabex-moderation-output-") as tmp:
            path = Path(tmp) / "result.mp4"
            await asyncio.to_thread(path.write_bytes, raw)
            await review_output_file(str(path))
    except OSError as exc:
        raise VideoModerationDenied(_UNAVAILABLE) from exc


async def review_input(prompt: str, *, images=(), videos=(), image_urls=(), video_urls=()) -> None:
    if not all_models_enabled():
        return
    await review_prompt(prompt)
    await _check_runtime()
    for refs, video in ((images, False), (videos, True)):
        for raw in refs:
            await review_bytes(raw, video=video)
    for refs, video in ((image_urls, False), (video_urls, True)):
        for url in refs:
            if url:
                await review_media(url, video=video)


async def review_request(payload: dict) -> None:
    if not enabled():
        return
    await review_prompt(str(payload.get("prompt") or ""))
    await _check_runtime()
    for field, video in (("reference_image_urls", False), ("reference_video_urls", True)):
        for url in payload.get(field) or ():
            await review_media(url, video=video)
    for field in ("first_frame_url", "last_frame_url"):
        if payload.get(field):
            await review_media(payload[field], video=False)


async def review_toapis_submission(redis, state_key: str, payload: dict) -> None:
    # Do not reinterpret an existing or uncertain submission as a local refusal.
    if await redis.get(state_key) not in (None, "prepared", b"prepared"):
        return
    try:
        await review_request(payload)
    except VideoModerationDenied as exc:
        rejected = await redis.eval("""
            local state = redis.call('GET', KEYS[1])
            if state and state ~= 'prepared' then return 0 end
            redis.call('SET', KEYS[1], 'rejected:moderation:' .. ARGV[1])
            return 1
        """, 1, state_key, str(exc))
        if rejected:
            raise


async def review_result(url: str) -> str:
    if enabled() or video_outputs_enabled():
        if seedance25_exposed_genitalia_only():
            await review_media(url, video=True, exposed_genitalia_only=True)
        else:
            await review_media(url, video=True)
    return url


async def review_delivery(url: str) -> None:
    if video_outputs_enabled():
        await review_media(url, video=True, exposed_genitalia_only=True)


def refund_legacy_denial(add_tokens, user_id: int, tokens: int, *, reason: str, ref_id: str, meta: dict) -> str:
    if not ref_id:
        raise ValueError("A moderation refund requires the original charge reference")
    ledger_id = str(uuid5(NAMESPACE_URL, f"nabex:video-moderation-refund:{user_id}:{ref_id}"))
    return add_tokens(user_id, tokens, reason=reason, ref_id=ref_id, meta=meta, ledger_id=ledger_id)


def failure_reason(error: BaseException | str) -> str | None:
    """Recover the policy reason through provider adapters and durable retries."""
    while isinstance(error, BaseException):
        if isinstance(error, VideoModerationDenied):
            return str(error) or _DENIED
        message = str(error)
        if message.startswith(("Проверка NABEX отклонила", "Проверка содержимого NABEX", "Проверка безопасности ToAPIs отклонила")):
            return message
        error = error.__cause__ or ""
    if error.startswith(("Проверка NABEX отклонила", "Проверка содержимого NABEX", "Проверка безопасности ToAPIs отклонила")):
        return error
    return None


def with_confirmed_refund(reason: str, tokens: int) -> str:
    return f"{reason}\nВозвращено токенов: {tokens}." if tokens > 0 else reason


async def telegram_refund_notice(reason: str, tokens: int, user_id: int) -> str:
    message = with_confirmed_refund(reason, tokens)
    if tokens > 0:
        from billing_db import get_balance
        balance = await asyncio.to_thread(get_balance, user_id)
        message += f"\nБаланс NABEX: {balance} ток."
    return message
