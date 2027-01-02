"""HappyWan (Kie.ai) request contract, conservative pricing and async runner."""
from __future__ import annotations

import asyncio
import os
import time
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence
from urllib.parse import urlsplit


from happywan_config import HAPPYWAN_QUEUE_NAME
from happywan_transport import (
    HappyWanFailed, HappyWanPending, RedisHappyWanJournal, poll_happywan, rejected_happywan, submit_happywan,
)

MODELS = {"standard": "happywan/video", "prime": "happywan/video-prime"}
STANDARD_CREDITS_PER_SECOND = {"480P": 10, "720P": 20, "1080P": 40}
RATIOS = {"adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
MODES = {"auto", "reference", "edit", "extend"}
HAPPYWAN_TARIFF_APPROVED = True
# Explicit opt-in; disabled by default in every deployment.
HAPPYWAN_GENERATION_ENABLED = os.getenv("HAPPYWAN_GENERATION_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
HAPPYWAN_NABEX_TOKENS_PER_SECOND = {"480P": 1, "720P": 2, "1080P": 4}


def happywan_tariff_summary() -> str:
    rates = ", ".join(
        f"{resolution.lower()} — {tokens}"
        for resolution, tokens in HAPPYWAN_NABEX_TOKENS_PER_SECOND.items()
    )
    return f"{rates} токена/сек"
KIE_API_TOKEN = (os.getenv("KIE_API_TOKEN") or os.getenv("KIE_API_KEY") or os.getenv("KIE_AI_API_KEY") or "").strip()
HAPPYWAN_TIMEOUT_SECONDS = max(120.0, float(os.getenv("HAPPYWAN_TIMEOUT_SECONDS", "7200") or "7200"))
HAPPYWAN_POLL_SECONDS = max(2.0, float(os.getenv("HAPPYWAN_POLL_SECONDS", "6") or "6"))


class HappyWanKieError(RuntimeError):
    pass


class HappyWanTaskFailedError(HappyWanKieError):
    pass


class HappyWanTaskPendingError(HappyWanKieError):
    pass


def _url(value):
    if not isinstance(value, str):
        raise ValueError("Media URL must be a string")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Expected HTTP(S) media URL")
    return value


def _urls(values, limit):
    if not isinstance(values, (tuple, list)) or len(values) > limit:
        raise ValueError("Invalid reference list or count")
    return [_url(value) for value in values]


def _seconds(value):
    try:
        seconds = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid media duration") from None
    if not seconds.is_finite() or not 2 <= seconds <= 45:
        raise ValueError("Media duration must be 2–45 seconds")
    return seconds


def normalize_happywan_resolution(value: Any, default: str = "720P") -> str:
    raw = str(value or default).strip().upper()
    aliases = {"480": "480P", "480P": "480P", "720": "720P", "720P": "720P", "1080": "1080P", "1080P": "1080P"}
    return aliases.get(raw, default if default in STANDARD_CREDITS_PER_SECOND else "720P")


def normalize_happywan_duration(value: Any, default: int = 5) -> int:
    try:
        out = int(value)
    except Exception:
        out = int(default)
    if out == -1:
        return -1
    return max(2, min(45, out))


def normalize_happywan_aspect_ratio(value: Any, default: str = "adaptive") -> str:
    raw = str(value or default).strip()
    return raw if raw in RATIOS else default


def validate_happywan_reference_counts(
    *,
    mode: str,
    image_count: int = 0,
    video_count: int = 0,
    audio_count: int = 0,
) -> None:
    """Validate reference counts shared by Workspace and Telegram HappyWan flows."""
    normalized_mode = str(mode or "").strip().lower()
    normalized_mode = {
        "omni_reference": "omni",
        "reference": "omni",
        "video_edit": "edit",
        "video_extend": "extend",
    }.get(normalized_mode, normalized_mode)
    counts = (image_count, video_count, audio_count)
    if any(type(count) is not int or count < 0 for count in counts):
        raise ValueError("Reference counts must be non-negative integers")
    if normalized_mode not in {"omni", "edit", "extend"}:
        raise ValueError("Unsupported HappyWan reference mode")
    if image_count > 50:
        raise ValueError("maximum 50 image references")
    if video_count > 10:
        raise ValueError("maximum 10 video references")
    if audio_count > 10:
        raise ValueError("maximum 10 audio references")
    if normalized_mode in {"edit", "extend"} and video_count != 1:
        raise ValueError("Edit / Extend requires exactly one source video")
    if normalized_mode == "omni" and image_count + video_count + audio_count < 1:
        raise ValueError("Omni Reference requires at least one reference")


def validate_happywan_telegram_references(
    *,
    mode: str,
    image_count: int = 0,
    video_count: int = 0,
    audio_count: int = 0,
) -> None:
    """Backward-compatible Telegram wrapper around the shared reference contract."""
    validate_happywan_reference_counts(
        mode=mode,
        image_count=image_count,
        video_count=video_count,
        audio_count=audio_count,
    )


def build_happywan_request(
    *, tier="standard", prompt="", resolution="720P", duration=5,
    aspect_ratio="adaptive", audio=True, mode="auto", first_frame_url="",
    last_frame_url="", reference_image_urls=(), reference_video_urls=(),
    reference_audio_urls=(), measured_video_seconds=(), measured_audio_seconds=(),
    output_format="mp4", return_last_frame=False,
):
    if tier not in MODELS or resolution not in STANDARD_CREDITS_PER_SECOND:
        raise ValueError("Unsupported HappyWan tier or resolution")
    if mode not in MODES or aspect_ratio not in RATIOS:
        raise ValueError("Unsupported HappyWan mode or aspect ratio")
    if type(duration) is not int or (duration != -1 and not 2 <= duration <= 45):
        raise ValueError("Duration must be -1 or an integer from 2 to 45")
    if not isinstance(prompt, str) or len(prompt) > 20000:
        raise ValueError("Invalid prompt")
    if type(audio) is not bool or type(return_last_frame) is not bool:
        raise ValueError("Expected boolean options")
    if output_format not in {"mp4", "mov"}:
        raise ValueError("Unsupported output format")
    images = _urls(reference_image_urls, 50)
    videos = _urls(reference_video_urls, 10)
    audios = _urls(reference_audio_urls, 10)
    frames = {key: _url(value) for key, value in (
        ("first_frame_url", first_frame_url), ("last_frame_url", last_frame_url)
    ) if value}
    if frames and (images or videos or audios):
        raise ValueError("Keyframes cannot be combined with reference media")
    if not (prompt.strip() or frames or images or videos or audios):
        raise ValueError("Prompt or media is required")
    if mode == "reference" and not (images or videos or audios):
        raise ValueError("Reference mode requires reference media")
    if mode in {"edit", "extend"} and (len(videos) != 1 or aspect_ratio != "adaptive"):
        raise ValueError("Edit/extend require one video and adaptive aspect ratio")
    if mode == "edit" and duration != -1:
        raise ValueError("Edit requires automatic duration")
    if len(measured_video_seconds) != len(videos) or len(measured_audio_seconds) != len(audios):
        raise ValueError("Server-measured media durations are required")
    video_seconds = sum((_seconds(x) for x in measured_video_seconds), Decimal(0))
    audio_seconds = sum((_seconds(x) for x in measured_audio_seconds), Decimal(0))
    if video_seconds > 45 or audio_seconds > 45:
        raise ValueError("Combined reference duration exceeds 45 seconds")
    max_output_seconds = 45 if duration == -1 else duration
    if video_seconds + max_output_seconds > 90:
        raise ValueError("Combined input and output video duration exceeds 90 seconds")
    payload = {
        "prompt": prompt.strip(), "resolution": resolution, "duration": duration,
        "aspect_ratio": aspect_ratio, "audio": audio, "reference_task_type": mode,
        "output_format": output_format, "return_last_frame": return_last_frame,
        "nsfw_checker": True, **frames,
    }
    for key, values in (("reference_image_urls", images), ("reference_video_urls", videos),
                        ("reference_audio_urls", audios)):
        if values:
            payload[key] = values
    return {"model": MODELS[tier], "input": payload}


def _normalize_happywan_pricing_mode(mode: Any) -> str:
    normalized = str(mode or "auto").strip().lower()
    normalized = {
        "text": "auto",
        "image": "auto",
        "text_to_video": "auto",
        "image_to_video": "auto",
        "omni": "reference",
        "omni_reference": "reference",
        "video_edit": "edit",
        "video_extend": "extend",
    }.get(normalized, normalized)
    if normalized not in MODES:
        raise ValueError("Unsupported HappyWan pricing mode")
    return normalized


def _happywan_output_reserved_seconds(*, mode: str, duration: int, input_seconds: Decimal) -> Decimal:
    """Reserve source-length output for Edit; cap genuinely automatic modes at 45s."""
    if mode == "edit":
        if duration != -1:
            raise ValueError("HappyWan Edit requires automatic duration")
        if input_seconds <= 0:
            raise ValueError("HappyWan Edit pricing requires a measured source video duration")
        # KIE documents Edit output as approximately the source clip duration.
        # Reserve that duration rather than charging the 45-second auto maximum.
        return input_seconds
    return Decimal(45 if duration == -1 else duration)


def quote_happywan_provider_credits(*, measured_video_seconds=(), **options):
    """Provider credits only; never confuse this with the NABEX retail tariff."""
    request = build_happywan_request(measured_video_seconds=measured_video_seconds, **options)
    if request["model"] != MODELS["standard"]:
        raise ValueError("Prime rates are not verified; keep Prime disabled")
    payload = request["input"]
    input_seconds = sum((_seconds(x) for x in measured_video_seconds), Decimal(0))
    mode = _normalize_happywan_pricing_mode(payload["reference_task_type"])
    output_seconds = _happywan_output_reserved_seconds(
        mode=mode, duration=payload["duration"], input_seconds=input_seconds
    )
    billable_seconds = input_seconds + output_seconds
    return int((billable_seconds * STANDARD_CREDITS_PER_SECOND[payload["resolution"]]).to_integral_value(rounding=ROUND_CEILING))


def happywan_tokens_for_seconds(
    *, resolution="720P", duration=5, input_video_seconds=0, mode="auto", tier="standard"
) -> Dict[str, Any]:
    """Quote the approved NABEX retail tariff; provider credits remain separate."""
    if not HAPPYWAN_TARIFF_APPROVED:
        raise ValueError("HappyWan retail tariff is not approved")
    if tier != "standard":
        raise ValueError("HappyWan Prime rates are not verified")
    normalized_resolution = normalize_happywan_resolution(resolution)
    normalized_duration = normalize_happywan_duration(duration)
    normalized_mode = _normalize_happywan_pricing_mode(mode)
    input_seconds = Decimal(str(input_video_seconds or 0))
    if not input_seconds.is_finite() or input_seconds < 0 or input_seconds > 45:
        raise ValueError("HappyWan input video duration must be between 0 and 45 seconds")
    output_seconds = _happywan_output_reserved_seconds(
        mode=normalized_mode, duration=normalized_duration, input_seconds=input_seconds
    )
    billable_seconds = input_seconds + output_seconds
    if billable_seconds > 90:
        raise ValueError("HappyWan combined input and output duration exceeds 90 seconds")
    rate = Decimal(str(HAPPYWAN_NABEX_TOKENS_PER_SECOND[normalized_resolution]))
    tokens = int((billable_seconds * rate).to_integral_value(rounding=ROUND_CEILING))
    provider_credits = int((billable_seconds * STANDARD_CREDITS_PER_SECOND[normalized_resolution]).to_integral_value(rounding=ROUND_CEILING))
    return {
        "tokens": tokens,
        "resolution": normalized_resolution,
        "input_video_seconds": float(input_seconds),
        "output_reserved_seconds": float(output_seconds),
        "billable_seconds": float(billable_seconds),
        "tokens_per_second": float(rate),
        "provider_credits_reserved": provider_credits,
    }


def happywan_tokens_for_run(*, measured_video_seconds=(), **options) -> Dict[str, Any]:
    request = build_happywan_request(measured_video_seconds=measured_video_seconds, **options)
    if request["model"] != MODELS["standard"]:
        raise ValueError("HappyWan Prime retail/provider rates are not verified")
    input_seconds = sum((_seconds(x) for x in measured_video_seconds), Decimal(0))
    return happywan_tokens_for_seconds(
        resolution=request["input"]["resolution"],
        duration=request["input"]["duration"],
        input_video_seconds=float(input_seconds),
        mode=request["input"]["reference_task_type"],
        tier="standard",
    )


def _guess_media(raw: bytes, kind: str, filename: str = "") -> tuple[str, str]:
    name = Path(str(filename or "")).name.lower()
    head = bytes(raw[:32])
    if kind in {"image", "frame"}:
        if head.startswith(b"\x89PNG") or name.endswith(".png"):
            return "png", "image/png"
        if head[:3] == b"\xff\xd8\xff" or name.endswith((".jpg", ".jpeg")):
            return "jpg", "image/jpeg"
        if (head.startswith(b"RIFF") and head[8:12] == b"WEBP") or name.endswith(".webp"):
            return "webp", "image/webp"
        if head.startswith(b"BM") or name.endswith(".bmp"):
            return "bmp", "image/bmp"
        if name.endswith((".tif", ".tiff")):
            return "tiff", "image/tiff"
        if name.endswith(".gif"):
            return "gif", "image/gif"
        if name.endswith((".heic", ".heif")):
            return ("heic", "image/heic") if name.endswith(".heic") else ("heif", "image/heif")
        raise HappyWanKieError("HappyWan image reference must be JPG, PNG, WEBP, BMP, TIFF, GIF, HEIC or HEIF")
    if kind == "audio":
        if name.endswith(".wav") or (head.startswith(b"RIFF") and head[8:12] == b"WAVE"):
            return "wav", "audio/wav"
        if name.endswith(".mp3") or head.startswith(b"ID3"):
            return "mp3", "audio/mpeg"
        raise HappyWanKieError("HappyWan audio reference must be MP3 or WAV")
    if kind == "video":
        if name.endswith(".mov"):
            return "mov", "video/quicktime"
        if name.endswith(".mp4") or (len(head) >= 12 and head[4:8] == b"ftyp"):
            return "mp4", "video/mp4"
        raise HappyWanKieError("HappyWan video reference must be MP4 or MOV")
    raise HappyWanKieError("Unsupported HappyWan reference kind")


def validate_happywan_image_bytes(raw: bytes, filename: str = "") -> tuple[str, str]:
    if not raw or len(raw) > 30 * 1024 * 1024:
        raise HappyWanKieError("HappyWan image reference must be non-empty and no larger than 30 MB")
    return _guess_media(bytes(raw), "image", filename)


def upload_happywan_reference_bytes(user_id: int, kind: str, idx: int, raw: bytes, *, filename: str = "") -> str:
    if not raw:
        raise HappyWanKieError("HappyWan reference file is empty")
    kind = str(kind or "").strip().lower()
    media_kind = "image" if kind == "frame" else kind
    limits = {"image": 30 * 1024 * 1024, "frame": 30 * 1024 * 1024,
              "video": 100 * 1024 * 1024, "audio": 15 * 1024 * 1024}
    if kind not in limits or len(raw) > limits[kind]:
        raise HappyWanKieError(f"HappyWan {kind} reference exceeds provider file-size limit")
    ext, content_type = _guess_media(raw, media_kind, filename)
    from kling_flow import upload_bytes_to_supabase
    path = f"happywan_inputs/{int(user_id)}/{int(time.time() * 1000)}_{int(idx)}_{kind}.{ext}"
    return upload_bytes_to_supabase(path, bytes(raw), content_type)


def upload_happywan_toapis_frame(user_id: int, raw: bytes) -> str:
    from hashlib import sha256
    from io import BytesIO
    from urllib.parse import urljoin

    from PIL import Image, ImageOps
    from billing_db import supabase

    validate_happywan_image_bytes(raw)
    try:
        with Image.open(BytesIO(raw)) as image:
            if not all(240 <= side <= 8000 for side in image.size):
                raise HappyWanKieError("HappyWan frame must be 240–8000 pixels per side")
            if image.format == "PNG":
                image.verify()
            else:
                buffer = BytesIO()
                ImageOps.exif_transpose(image).convert("RGB").save(buffer, format="PNG")
                raw = buffer.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HappyWanKieError("Invalid HappyWan frame") from exc
    if len(raw) > 30 * 1024 * 1024:
        raise HappyWanKieError("HappyWan PNG frame exceeds 30 MB")

    bucket_name = os.getenv("WORKSPACE_VIDEOS_BUCKET", "").strip() or "workspace-videos"
    bucket = supabase.storage.from_(bucket_name)
    path = f"happywan_inputs/{int(user_id)}/{sha256(raw).hexdigest()}.png"
    bucket.upload(path, raw, file_options={"content-type": "image/png", "upsert": "true"})
    signed = bucket.create_signed_url(path, 24 * 60 * 60)
    url = signed.get("signedURL") or signed.get("signedUrl")
    if not url:
        raise HappyWanKieError("Could not sign the HappyWan PNG frame")
    return urljoin(os.getenv("SUPABASE_URL", "").rstrip("/") + "/", url)


async def _notify_task_id(callback: Optional[Callable[[str], Any]], task_id: str) -> None:
    if not callback:
        return
    attempt = 0
    while True:
        attempt += 1
        try:
            result = callback(task_id)
            if hasattr(result, "__await__"):
                await result
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[happywan] taskId persistence pending task_id={task_id} attempt={attempt}: {exc}", flush=True)
            await asyncio.sleep(min(5.0, 1.0 + attempt * 0.25))


async def run_happywan_video(
    *,
    user_id: int,
    job_id: str,
    charge_ref_id: str,
    prompt: str,
    resolution: Any = "720P",
    duration: Any = 5,
    aspect_ratio: Any = "adaptive",
    audio: bool = True,
    mode: str = "auto",
    tier: str = "standard",
    first_frame: Optional[bytes] = None,
    last_frame: Optional[bytes] = None,
    first_frame_url: str = "",
    last_frame_url: str = "",
    reference_images: Sequence[bytes] | None = None,
    reference_videos: Sequence[bytes] | None = None,
    reference_audios: Sequence[bytes] | None = None,
    reference_image_urls: Sequence[str] | None = None,
    reference_video_urls: Sequence[str] | None = None,
    reference_audio_urls: Sequence[str] | None = None,
    measured_video_seconds: Sequence[float] = (),
    measured_audio_seconds: Sequence[float] = (),
    output_format: str = "mp4",
    return_last_frame: bool = False,
    on_task_id: Optional[Callable[[str], Any]] = None,
    resume_task_id: str = "",
    initial_submission: bool = False,
    backend: str = "kie",
) -> str:
    # Turning off generation must stop new provider submissions, but an already
    # accepted KIE task still needs polling so we do not refund a live provider job.
    task_id = str(resume_task_id or "").strip()
    job_id = str(job_id or "").strip()
    if not job_id or not str(charge_ref_id or "").strip():
        raise HappyWanKieError("HappyWan job ID and charge reference are required")
    if not HAPPYWAN_GENERATION_ENABLED and not task_id and initial_submission:
        raise HappyWanKieError("HappyWan generation is disabled pending safety verification")
    if not task_id:
        from queue_redis import get_redis

        journal = RedisHappyWanJournal(await get_redis(HAPPYWAN_QUEUE_NAME))
        rejection = await journal.get_rejection_code(job_id)
        if rejection:
            raise HappyWanTaskFailedError(str(rejected_happywan(rejection)))
    if not HAPPYWAN_GENERATION_ENABLED and not task_id:
        raise HappyWanKieError("HappyWan generation is disabled pending safety verification")
    if tier != "standard":
        raise HappyWanKieError("HappyWan Prime is disabled until its separate input/output rates are verified")
    if backend not in {"kie", "toapis"}:
        raise HappyWanTaskPendingError("Unknown stored HappyWan backend")
    token = KIE_API_TOKEN
    poll = poll_happywan
    if backend == "toapis":
        from happywan_transport import poll_toapis

        token = os.getenv("TOAPIS_HAPPYWAN_KEY", "").strip()
        poll = poll_toapis
        if not token:
            raise HappyWanTaskPendingError("HappyWan ToAPIs credentials unavailable")
    if not token:
        raise HappyWanKieError("KIE API token is not configured")
    import httpx
    timeout = httpx.Timeout(max(60.0, HAPPYWAN_TIMEOUT_SECONDS + 120.0), connect=60.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=backend == "kie") as client:
        if task_id:
            await _notify_task_id(on_task_id, task_id)
        else:
            image_urls = list(reference_image_urls or [])
            video_urls = list(reference_video_urls or [])
            audio_urls = list(reference_audio_urls or [])
            for idx, raw in enumerate([bytes(x) for x in list(reference_images or []) if x], start=1):
                image_urls.append(await asyncio.to_thread(upload_happywan_reference_bytes, user_id, "image", idx, raw))
            for idx, raw in enumerate([bytes(x) for x in list(reference_videos or []) if x], start=1):
                video_urls.append(await asyncio.to_thread(upload_happywan_reference_bytes, user_id, "video", idx, raw))
            for idx, raw in enumerate([bytes(x) for x in list(reference_audios or []) if x], start=1):
                audio_urls.append(await asyncio.to_thread(upload_happywan_reference_bytes, user_id, "audio", idx, raw))
            ff_url = str(first_frame_url or "").strip()
            lf_url = str(last_frame_url or "").strip()
            if backend == "toapis":
                if first_frame:
                    ff_url = await asyncio.to_thread(upload_happywan_toapis_frame, user_id, first_frame)
                if last_frame:
                    lf_url = await asyncio.to_thread(upload_happywan_toapis_frame, user_id, last_frame)
            else:
                if first_frame:
                    ff_url = await asyncio.to_thread(upload_happywan_reference_bytes, user_id, "frame", 1, bytes(first_frame))
                if last_frame:
                    lf_url = await asyncio.to_thread(upload_happywan_reference_bytes, user_id, "frame", 2, bytes(last_frame))
            request = build_happywan_request(
                tier=tier, prompt=prompt, resolution=normalize_happywan_resolution(resolution),
                duration=normalize_happywan_duration(duration), aspect_ratio=normalize_happywan_aspect_ratio(aspect_ratio),
                audio=bool(audio), mode=str(mode or "auto").strip().lower(),
                first_frame_url=ff_url, last_frame_url=lf_url,
                reference_image_urls=image_urls, reference_video_urls=video_urls,
                reference_audio_urls=audio_urls,
                measured_video_seconds=measured_video_seconds,
                measured_audio_seconds=measured_audio_seconds,
                output_format=output_format, return_last_frame=bool(return_last_frame),
            )
            if backend == "toapis":
                from happywan_transport import toapis_request

                if not ff_url or image_urls or video_urls or audio_urls or mode != "auto":
                    raise HappyWanKieError("ToAPIs HappyWan requires the photo-to-video mode")
                request = toapis_request(request, job_id)
            from happywan_billing import mark_happywan_submission_started
            can_create = await asyncio.to_thread(
                mark_happywan_submission_started, charge_ref_id, job_id=str(job_id)
            ) if initial_submission else False
            try:
                task_id = await submit_happywan(
                    client=client, journal=journal, job_id=job_id,
                    payload=request, token=token, initial_submission=bool(can_create), backend=backend,
                )
            except HappyWanFailed as exc:
                raise HappyWanTaskFailedError(str(exc)) from exc
            except HappyWanPending as exc:
                raise HappyWanTaskPendingError(str(exc)) from exc
            await _notify_task_id(on_task_id, task_id)

        started = time.monotonic()
        last_error = ""
        while True:
            try:
                result = await poll(client=client, task_id=task_id, token=token)
                if result:
                    urls = result.get("result_urls") or []
                    if urls:
                        return str(urls[0])
                    last_error = "HappyWan success response did not contain result URLs"
            except HappyWanFailed as exc:
                raise HappyWanTaskFailedError(str(exc)) from exc
            except HappyWanPending as exc:
                last_error = str(exc)
            if time.monotonic() - started >= HAPPYWAN_TIMEOUT_SECONDS:
                raise HappyWanTaskPendingError(
                    f"HappyWan task remains unresolved; taskId={task_id}; detail={last_error or 'poll timeout'}"
                )
            await asyncio.sleep(HAPPYWAN_POLL_SECONDS)
