import os
import asyncio
import json
import base64
import shutil
import socket
import subprocess
import tempfile
from contextlib import ExitStack, asynccontextmanager
import uuid
from typing import Any, BinaryIO, Dict, Optional

import httpx
import seedance_standard_toapis
import video_moderation as moderation
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.services.supabase_fallback import supabase_connection_fallback
from app.services.workspace_storage_urls import workspace_storage_download_url, workspace_storage_public_url
from gen_queue_control import GenQueueControl, WorkerActivity
from queue_redis import get_redis

from nano_banana_pro import handle_nano_banana_pro
from nano_banana_pro_new_kie import handle_nano_banana_pro_new
from telegram_generation_repeat import magi2_completed_markup, result_keyboard
from app.services import nano_banana_pro_billing
from nano_banana_2_piapi import handle_nano_banana_2
from billing_db import add_tokens, record_seedance_kie_task_id
from seedance_kie import SeedanceKieTaskFailed, StagedReference, run_seedance_kie_image_to_video, run_seedance_kie_omni_reference, run_seedance_kie_text_to_video

# --- Telegram ---
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")  # must be set in Render env
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else None
TG_FILE = f"https://api.telegram.org/file/bot{BOT_TOKEN}" if BOT_TOKEN else None

# --- Main service (for download button "Скачать оригинал 2К") ---
MAIN_INTERNAL_URL = os.getenv("MAIN_INTERNAL_URL", "").strip().rstrip("/")
INTERNAL_API_KEY = os.getenv("INTERNAL_API_KEY", "").strip()

# --- Concurrency inside ONE worker instance (scale instances on Render too) ---
MAX_CONCURRENCY = int(os.getenv("GEN_WORKER_CONCURRENCY", "5"))
GEN_QUEUE_NAME = (os.getenv("GEN_QUEUE_NAME", "gen") or "gen").strip() or "gen"

# progress behavior (Telegram edits)
PROGRESS_STEP_SEC = float(os.getenv("PHOTOSESSION_PROGRESS_STEP_SEC", "3"))
PROGRESS_SEQUENCE = os.getenv("PHOTOSESSION_PROGRESS_SEQ", "10,25,45,65,85,95").strip()

SEEDANCE_KIE_AUDIO_MAX_DURATION_SEC = float(os.getenv("SEEDANCE_KIE_AUDIO_MAX_DURATION_SEC", "15.0") or "15.0")


def _guess_seedance_kie_audio_ext(raw: bytes) -> str:
    head = bytes((raw or b"")[:64])
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return "mov"
        if brand in {b"M4A ", b"M4B ", b"M4P "}:
            return "m4a"
        return "mp4"
    if head.startswith(b"ID3"):
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "mp3"
    return "bin"


def _probe_seedance_kie_audio_duration(raw: bytes, ext: str) -> float:
    if not raw or not shutil.which("ffprobe"):
        return 0.0
    suffix = f".{(ext or 'bin').strip('.').lower() or 'bin'}"
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(raw)
            tmp.flush()
            tmp_path = tmp.name
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                tmp_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            return 0.0
        payload = json.loads(proc.stdout or "{}")
        return float(((payload.get("format") or {}).get("duration")) or 0.0)
    except Exception:
        return 0.0
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _normalize_seedance_kie_audio_ref(raw: bytes) -> bytes:
    """Convert Telegram Seedance KIE Omni audio refs to stable MP3.

    Handles MP3/WAV/M4A/AAC/OGG/OPUS and Telegram voice messages (OGG/Opus),
    plus MP4/MOV containers that have an audio stream. KIE then receives a clean
    MP3 URL instead of device/provider-specific audio containers.
    """
    raw = bytes(raw or b"")
    if not raw:
        return raw

    ext = _guess_seedance_kie_audio_ext(raw)
    initial_duration = _probe_seedance_kie_audio_duration(raw, ext)
    if initial_duration > SEEDANCE_KIE_AUDIO_MAX_DURATION_SEC:
        raise RuntimeError("Seedance 2.0 audio reference должен быть не длиннее 15 секунд.")

    if not shutil.which("ffmpeg"):
        if ext == "mp3":
            return raw
        raise RuntimeError("Для конвертации audio reference в MP3 на worker нужен ffmpeg.")

    src_path = None
    dst_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext or 'bin'}") as src:
            src.write(raw)
            src.flush()
            src_path = src.name
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as dst:
            dst_path = dst.name
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-i", src_path,
                "-vn", "-map", "0:a:0",
                "-acodec", "libmp3lame", "-ar", "44100", "-ac", "2", "-b:a", "128k",
                dst_path,
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[:500]
            raise RuntimeError(f"Не удалось преобразовать audio reference в MP3: {err or 'ffmpeg error'}")
        with open(dst_path, "rb") as fh:
            normalized = fh.read()
        if not normalized:
            raise RuntimeError("Не удалось преобразовать audio reference в MP3: пустой файл.")
        normalized_duration = _probe_seedance_kie_audio_duration(normalized, "mp3")
        if normalized_duration > SEEDANCE_KIE_AUDIO_MAX_DURATION_SEC:
            raise RuntimeError("Seedance 2.0 audio reference должен быть не длиннее 15 секунд.")
        return normalized
    finally:
        for path in (src_path, dst_path):
            if path:
                try:
                    os.unlink(path)
                except Exception:
                    pass


async def tg_send_message(chat_id: int, text: str, reply_markup: Optional[dict] = None) -> Optional[int]:
    """Send a message and return Telegram message_id (or None)."""
    if not TG_API:
        print("TELEGRAM_BOT_TOKEN not set; cannot send message")
        return None

    payload = {
        "chat_id": chat_id,
        "text": text,
    }

    if reply_markup is not None:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)

    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.post(f"{TG_API}/sendMessage", json=payload)

        try:
            j = r.json()
            if j.get("ok"):
                return int((j.get("result") or {}).get("message_id") or 0) or None
        except Exception:
            pass

    return None


async def tg_edit_message_text(chat_id: int, message_id: int, text: str) -> None:
    """Edit message text. Ignores common Telegram 400 errors like 'message is not modified'."""
    if not TG_API:
        return
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.post(
            f"{TG_API}/editMessageText",
            json={"chat_id": chat_id, "message_id": int(message_id), "text": text},
        )
        if r.status_code == 400:
            # Often happens when text didn't change or message can't be edited anymore.
            return



async def register_dl2k_slot(chat_id: int, user_id: int, image_bytes: bytes) -> Optional[str]:
    """
    Ask main service to register a temporary download slot for inline callback button.
    Returns token for callback_data "dl2k:<token>".
    """
    if not MAIN_INTERNAL_URL:
        return None
    if not image_bytes:
        return None

    headers = {}
    if INTERNAL_API_KEY:
        headers["x-internal-key"] = INTERNAL_API_KEY

    payload = {
        "chat_id": int(chat_id),
        "user_id": int(user_id),
        "bytes_b64": base64.b64encode(image_bytes).decode("ascii"),
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(f"{MAIN_INTERNAL_URL}/internal/dl2k", json=payload, headers=headers)
            if r.status_code != 200:
                return None
            j = r.json()
            if j.get("ok") and j.get("token"):
                return str(j["token"])
    except Exception:
        return None
    return None

def _detect_image_ext_from_bytes(payload: bytes, fallback: str = "jpg") -> str:
    head = bytes(payload[:16] if payload else b"")
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return (str(fallback or "jpg").strip().lower().lstrip(".") or "jpg")


def _image_mime_type(ext: str) -> str:
    raw = str(ext or "jpg").strip().lower().lstrip(".") or "jpg"
    if raw == "jpeg":
        raw = "jpg"
    if raw == "png":
        return "image/png"
    if raw == "webp":
        return "image/webp"
    return "image/jpeg"


async def _tg_post_multipart(method: str, *, data: dict, files: dict, timeout: float = 60.0) -> dict:
    if not TG_API:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(f"{TG_API}/{method}", data=data, files=files)
    try:
        payload = r.json()
    except Exception:
        payload = {}
    if r.status_code >= 400 or not payload.get("ok"):
        detail = None
        if isinstance(payload, dict):
            detail = payload.get("description") or payload.get("error")
        detail = detail or (r.text[:400] if hasattr(r, "text") else "") or f"Telegram {method} failed with HTTP {r.status_code}"
        raise RuntimeError(detail)
    return payload if isinstance(payload, dict) else {}


async def tg_send_photo_bytes(
    chat_id: int,
    photo_bytes: bytes,
    *,
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
    filename: Optional[str] = None,
    mime_type: Optional[str] = None,
    allow_fallback: bool = True,
) -> Optional[int]:
    if not TG_API:
        print("TELEGRAM_BOT_TOKEN not set; cannot send photo")
        return None

    ext = _detect_image_ext_from_bytes(photo_bytes, fallback="jpg")
    if ext == "jpeg":
        ext = "jpg"
    safe_filename = str(filename or f"result.{ext}").strip() or f"result.{ext}"
    safe_mime = str(mime_type or _image_mime_type(ext)).strip() or _image_mime_type(ext)

    # Telegram sendPhoto is fragile for large PNG/WEBP and large originals.
    # For non-JPEG or big files, send as document right away.
    if ext != "jpg" or len(photo_bytes or b"") > 9_500_000:
        return await tg_send_document_bytes(
            chat_id,
            photo_bytes,
            filename=safe_filename,
            caption=caption,
            reply_markup=_document_reply_markup(reply_markup),
        )

    data = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"photo": (safe_filename, photo_bytes, safe_mime)}

    try:
        payload = await _tg_post_multipart("sendPhoto", data=data, files=files, timeout=60.0)
        return int((payload.get("result") or {}).get("message_id") or 0) or None
    except Exception as e:
        if not allow_fallback:
            raise
        print(f"sendPhoto failed, fallback to sendDocument: {e}")
        return await tg_send_document_bytes(
            chat_id,
            photo_bytes,
            filename=safe_filename,
            caption=caption,
            reply_markup=_document_reply_markup(reply_markup),
        )


def _document_reply_markup(reply_markup: Optional[dict]) -> Optional[dict]:
    """
    Remove only the redundant dl2k download button when an image is sent as a
    Telegram document. A document already contains the original, uncompressed
    file. Other inline buttons (for example Midjourney actions) are preserved.
    """
    if not isinstance(reply_markup, dict):
        return reply_markup

    keyboard = reply_markup.get("inline_keyboard")
    if not isinstance(keyboard, list):
        return reply_markup

    changed = False
    filtered_keyboard = []
    for row in keyboard:
        if not isinstance(row, list):
            filtered_keyboard.append(row)
            continue

        filtered_row = []
        for button in row:
            callback_data = ""
            if isinstance(button, dict):
                callback_data = str(button.get("callback_data") or "").strip()
            if callback_data.startswith("dl2k:"):
                changed = True
                continue
            filtered_row.append(button)

        if filtered_row:
            filtered_keyboard.append(filtered_row)
        elif row:
            changed = True

    if not changed:
        return reply_markup
    if not filtered_keyboard:
        return None

    result = dict(reply_markup)
    result["inline_keyboard"] = filtered_keyboard
    return result


async def tg_send_document_bytes(
    chat_id: int,
    doc_bytes: bytes,
    *,
    filename: str = "file.jpg",
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
) -> Optional[int]:
    """Send a document (keeps original quality, unlike photo)."""
    if not TG_API:
        print("TELEGRAM_BOT_TOKEN not set; cannot send document")
        return None
    data = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"document": (filename, doc_bytes, "application/octet-stream")}
    payload = await _tg_post_multipart("sendDocument", data=data, files=files, timeout=60.0)
    return int((payload.get("result") or {}).get("message_id") or 0) or None


async def tg_send_video_bytes(
    chat_id: int,
    video_bytes: bytes | BinaryIO,
    *,
    filename: str = "video.mp4",
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
) -> None:
    """Send a video as multipart upload (most reliable)."""
    if not TG_API:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    data = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"video": (filename, video_bytes, "video/mp4")}
    async with httpx.AsyncClient(timeout=180.0) as client:
        r = await client.post(f"{TG_API}/sendVideo", data=data, files=files)
        try:
            j = r.json()
            if j.get("ok"):
                return
            raise RuntimeError(j.get("description") or "Telegram sendVideo failed")
        except Exception:
            if r.status_code >= 300:
                raise RuntimeError(f"Telegram sendVideo failed: {r.status_code} {r.text[:400]}")
            raise

def _seedance_continue_kb(task_id: str) -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🎬 Продолжить видео", "callback_data": f"seedance_extend:{task_id}"}]
        ]
    }

async def tg_get_file_path(file_id: str) -> Optional[str]:
    """Telegram getFile -> file_path"""
    if not TG_API:
        return None
    async with httpx.AsyncClient(timeout=20.0) as client:
        r = await client.get(f"{TG_API}/getFile", params={"file_id": file_id})
        r.raise_for_status()
        j = r.json()
        if not j.get("ok"):
            return None
        return (j.get("result") or {}).get("file_path")


async def tg_file_url_by_id(file_id: str) -> str:
    """Build a downloadable Telegram file URL from file_id (for ModelArk JSON mode)."""
    if not TG_FILE:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    file_path = await tg_get_file_path(file_id)
    if not file_path:
        raise RuntimeError("Telegram getFile returned no file_path")
    return f"{TG_FILE}/{file_path}"

async def http_get_bytes(url: str, *, timeout: float = 120.0) -> bytes:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        r = await client.get(workspace_storage_download_url(url))
        r.raise_for_status()
        return r.content


async def tg_download_file_bytes(file_id: str) -> tuple[bytes, str]:
    """Download a Telegram file by file_id. Returns (bytes, guessed_ext)."""
    if not TG_FILE:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    file_path = await tg_get_file_path(file_id)
    if not file_path:
        raise RuntimeError("Telegram getFile returned no file_path")
    url = f"{TG_FILE}/{file_path}"
    data = await http_get_bytes(url, timeout=60.0)
    ext = "jpg"
    fp = file_path.lower()
    for e in ("jpg", "jpeg", "png", "webp"):
        if fp.endswith("." + e):
            ext = "jpg" if e == "jpeg" else e
            break
    return data, ext


async def tg_download_file_to_stream(file_id: str, stream: BinaryIO) -> int:
    """Download Telegram media without retaining the complete HTTP response."""
    if not TG_FILE:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    file_path = await tg_get_file_path(file_id)
    if not file_path:
        raise RuntimeError("Telegram getFile returned no file_path")
    size = 0
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            async with client.stream("GET", workspace_storage_download_url(f"{TG_FILE}/{file_path}")) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=256 * 1024):
                    stream.write(chunk)
                    size += len(chunk)
        stream.seek(0)
        return size
    except BaseException:
        stream.seek(0)
        stream.truncate(0)
        raise


# --- PiAPI Seedance 2.0 (Text/Image -> Video) ---
PIAPI_BASE_URL = os.getenv("PIAPI_BASE_URL", "https://api.piapi.ai").strip().rstrip("/")
PIAPI_API_KEY = os.getenv("PIAPI_API_KEY", "").strip()

# --- Supabase Storage (for Seedance reference images: MUST be public URLs for PiAPI) ---
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
SEEDANCE_REF_BUCKET = os.getenv("SEEDANCE_REF_BUCKET", "seedance-refs").strip()
SEEDANCE_REF_PREFIX = os.getenv("SEEDANCE_REF_PREFIX", "refs").strip().strip("/")

def _supabase_public_object_url(path: str) -> str:
    url = f"{SUPABASE_URL}/storage/v1/object/public/{SEEDANCE_REF_BUCKET}/{path.lstrip('/')}"
    return workspace_storage_public_url(url)

async def supabase_upload_public_bytes(data: bytes, *, ext: str = "jpg") -> str:
    """Upload bytes to Supabase Storage public bucket and return public URL."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise RuntimeError("SUPABASE_URL / SUPABASE_SERVICE_KEY not set in worker env")
    # unique path
    key = f"{SEEDANCE_REF_PREFIX}/{uuid.uuid4().hex}.{ext}"
    put_url = f"{SUPABASE_URL}/storage/v1/object/{SEEDANCE_REF_BUCKET}/{key}"
    headers = {
        "authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "apikey": SUPABASE_SERVICE_KEY,
        "x-upsert": "true",
        "content-type": "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}",
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.put(put_url, headers=headers, content=data)
        if r.status_code >= 300:
            raise RuntimeError(f"Supabase upload failed: {r.status_code} {r.text[:400]}")
    return _supabase_public_object_url(key)

SEEDANCE_TIMEOUT_SEC = int(os.getenv("SEEDANCE_TIMEOUT_SEC", "7200"))  # up to 2h (queue may be long)
SEEDANCE_POLL_SEC = float(os.getenv("SEEDANCE_POLL_SEC", "6"))
SEEDANCE_GET_RETRIES = int(os.getenv("SEEDANCE_GET_RETRIES", "3"))
SEEDANCE_GET_RETRY_DELAY_SEC = float(os.getenv("SEEDANCE_GET_RETRY_DELAY_SEC", "3"))
SEEDANCE_RECOVERY_CHECKS = int(os.getenv("SEEDANCE_RECOVERY_CHECKS", "3"))
SEEDANCE_RECOVERY_DELAY_SEC = float(os.getenv("SEEDANCE_RECOVERY_DELAY_SEC", "8"))


async def _piapi_seedance_create_task(*, task_type: str, prompt: Optional[str] = None,
                                     duration: Optional[int] = None,
                                     aspect_ratio: Optional[str] = None,
                                     image_urls: Optional[list[str]] = None,
                                     parent_task_id: Optional[str] = None,
                                     service_mode: str = "public",
                                     resolution: Optional[str] = None) -> dict:
    if not PIAPI_API_KEY:
        raise RuntimeError("PIAPI_API_KEY not set")
    if not PIAPI_BASE_URL:
        raise RuntimeError("PIAPI_BASE_URL not set")
    body: dict = {"model": "seedance", "task_type": task_type, "input": {}}
    if prompt is not None:
        body["input"]["prompt"] = prompt
    if duration is not None:
        body["input"]["duration"] = int(duration)
    if aspect_ratio is not None:
        body["input"]["aspect_ratio"] = aspect_ratio
    if resolution is not None:
        body["input"]["resolution"] = str(resolution)
    if image_urls:
        body["input"]["image_urls"] = image_urls
    if parent_task_id:
        body["input"]["parent_task_id"] = parent_task_id
    body["config"] = {"service_mode": service_mode}
    headers = {"X-API-Key": PIAPI_API_KEY}
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(f"{PIAPI_BASE_URL}/api/v1/task", headers=headers, json=body)
        try:
            j = r.json()
        except Exception:
            j = {}
        if r.status_code >= 300:
            raise RuntimeError(f"PiAPI seedance create failed: {r.status_code} {r.text[:600]}")
        if not isinstance(j, dict):
            raise RuntimeError("PiAPI seedance create: bad JSON")
        return j


async def _piapi_seedance_get_task(task_id: str) -> dict:
    if not PIAPI_API_KEY:
        raise RuntimeError("PIAPI_API_KEY not set")
    headers = {"X-API-Key": PIAPI_API_KEY}
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.get(f"{PIAPI_BASE_URL}/api/v1/task/{task_id}", headers=headers)
        try:
            j = r.json()
        except Exception:
            j = {}
        if r.status_code >= 300:
            raise RuntimeError(f"PiAPI seedance get failed: {r.status_code} {r.text[:600]}")
        if not isinstance(j, dict):
            raise RuntimeError("PiAPI seedance get: bad JSON")
        return j


def _seedance_should_retry_get(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    retry_markers = (
        "piapi seedance get failed: 401",
        "piapi seedance get failed: 408",
        "piapi seedance get failed: 409",
        "piapi seedance get failed: 425",
        "piapi seedance get failed: 429",
        "piapi seedance get failed: 500",
        "piapi seedance get failed: 502",
        "piapi seedance get failed: 503",
        "piapi seedance get failed: 504",
        "timed out",
        "timeout",
        "temporarily unavailable",
        "connection reset",
        "read error",
        "connect error",
        "network",
    )
    return any(marker in msg for marker in retry_markers)


async def _piapi_seedance_get_task_with_retry(task_id: str, *, retries: int, delay_s: float) -> dict:
    attempt = 0
    last_exc: Optional[Exception] = None
    max_attempts = max(0, int(retries))
    while attempt <= max_attempts:
        try:
            return await _piapi_seedance_get_task(task_id)
        except Exception as exc:
            last_exc = exc
            if attempt >= max_attempts or not _seedance_should_retry_get(exc):
                raise
            await asyncio.sleep(max(0.5, float(delay_s)))
            attempt += 1
    if last_exc:
        raise last_exc
    raise RuntimeError("Seedance get task failed without exception")


def _seedance_status_lower(resp: dict) -> str:
    """PiAPI can return fields either top-level or under data."""
    if not isinstance(resp, dict):
        return ""
    if resp.get("status"):
        return str(resp.get("status") or "").lower().strip()
    d = resp.get("data") or {}
    if isinstance(d, dict):
        return str(d.get("status") or "").lower().strip()
    return ""


def _first_http_url(*vals: Any) -> Optional[str]:
    for v in vals:
        if isinstance(v, str) and v.startswith("http"):
            return workspace_storage_public_url(v)
    return None


def _seedance_extract_output_url(resp: dict) -> Optional[str]:
    if not isinstance(resp, dict):
        return None
    d = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    out = (d.get("output") or {}) if isinstance(d, dict) else {}
    if isinstance(out, dict):
        u = _first_http_url(
            out.get("video"),  # <-- most common for Seedance
            out.get("video_url"), out.get("videoUrl"),
            out.get("url"), out.get("mp4_url"), out.get("mp4Url"),
            out.get("file_url"), out.get("fileUrl"),
        )
        if u:
            return u
        urls = out.get("video_urls") or out.get("videoUrls")
        if isinstance(urls, list):
            for x in urls:
                u2 = _first_http_url(x)
                if u2:
                    return u2
    return None


async def _piapi_seedance_wait(task_id: str, *, timeout_s: int, poll_s: float) -> dict:
    t0 = asyncio.get_event_loop().time()
    last = None
    while True:
        last = await _piapi_seedance_get_task_with_retry(
            task_id,
            retries=SEEDANCE_GET_RETRIES,
            delay_s=SEEDANCE_GET_RETRY_DELAY_SEC,
        )
        st = _seedance_status_lower(last)
        if st in ("completed", "failed"):
            return last
        if (asyncio.get_event_loop().time() - t0) > float(timeout_s):
            raise TimeoutError("Seedance: timeout while waiting")
        await asyncio.sleep(poll_s)


async def _seedance_progress_message(job, chat_id, toapis_job_id):
    text = "⏳ Seedance: отправляю задачу…"
    if not toapis_job_id:
        return await tg_send_message(chat_id, text)
    if job.get("seedance_progress_id"):
        return int(job["seedance_progress_id"])
    # Jobs queued before the API rollout have no message ID in their payload.
    redis = await get_redis()
    key = f"nabex:seedance-toapis:telegram:progress:{chat_id}:{toapis_job_id}"
    if await redis.set(key, "sending", nx=True):
        message_id = await tg_send_message(chat_id, text)
        if message_id:
            await redis.set(key, str(message_id))
            return message_id
    value = await redis.get(key)
    if value and value.isdigit():
        return int(value)
    raise seedance_standard_toapis.ToAPIsPending("Legacy Telegram progress message needs reconciliation")


_SEEDANCE_KIE_REPEAT_FIELDS = (
    "prompt", "mode", "seedance_model", "task_type", "duration", "aspect_ratio", "resolution",
    "enable_audio", "image_file_ids", "video_file_ids", "video_durations_sec", "audio_file_ids", "audio_durations_sec",
)


async def _seedance_kie_repeat_keyboard(job, *, keyboard=None):
    if not job or job.get("provider_kind") != "seedance_kie" or not job.get("seedance_model"):
        return keyboard
    return await result_keyboard(job, "seedance_kie", _SEEDANCE_KIE_REPEAT_FIELDS, keyboard=keyboard)


async def _edit_seedance_video(chat_id, message_id, url, *, reply_markup=None):
    # Every attempt targets the original acknowledgement, including binary fallback.
    # An ambiguous response can therefore be retried without creating another post.
    target = {"chat_id": chat_id, "message_id": message_id}
    media = {"type": "video", "media": url, "caption": "🎬 Seedance 2.0 видео",
             "supports_streaming": True}
    endpoint = f"{TG_API}/editMessageMedia"
    keyboard = {"reply_markup": reply_markup} if reply_markup else {}

    def confirmed(response):
        result = response.json()
        if response.status_code == 400 and "message is not modified" in str(result.get("description", "")).lower():
            return True
        msg = result.get("result") or {}
        # Telegram can classify a silent MP4 as an animation.
        animation = msg.get("animation") or {}
        return bool(result.get("ok") and msg.get("message_id") == message_id and
                    (msg.get("video") or animation.get("mime_type") == "video/mp4"))

    async with httpx.AsyncClient(timeout=180) as client:
        reply = await client.post(endpoint, json={**target, "media": media, **keyboard})
        if confirmed(reply):
            return
        if reply.status_code not in (200, 400):
            raise RuntimeError(f"Telegram media edit unconfirmed ({reply.status_code})")
        with tempfile.TemporaryFile(mode="w+b") as video:
            async with client.stream("GET", workspace_storage_download_url(url), follow_redirects=True) as source:
                source.raise_for_status()
                async for chunk in source.aiter_bytes(chunk_size=256 * 1024):
                    video.write(chunk)
            video.seek(0)
            media["media"] = "attach://video"
            form = {**target, "media": json.dumps(media)}
            if reply_markup:
                form["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
            reply = await client.post(endpoint, data=form,
                                      files={"video": ("seedance.mp4", video, "video/mp4")})
            if not confirmed(reply):
                raise RuntimeError(f"Telegram video upload edit unconfirmed ({reply.status_code})")


async def tg_send_video_from_url(chat_id: int, video_url: str, caption: str = "", *, reply_markup=None) -> None:
    """Try sending via URL, fallback to direct upload if Telegram rejects the URL."""
    if not TG_API:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set")
    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        payload = {"chat_id": chat_id, "video": video_url, "caption": caption}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        r = await client.post(
            f"{TG_API}/sendVideo",
            json=payload,
        )
        ok = False
        desc = ""
        try:
            j = r.json()
            ok = bool(j.get("ok"))
            desc = str(j.get("description") or "")
        except Exception:
            ok = False
        if r.status_code < 300 and ok:
            return

    # Keep large fallback videos out of the Python heap, including during upload.
    try:
        with tempfile.TemporaryFile(mode="w+b") as video:
            async with httpx.AsyncClient(timeout=180.0, follow_redirects=True) as client:
                async with client.stream("GET", workspace_storage_download_url(video_url)) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes(chunk_size=256 * 1024):
                        video.write(chunk)
            video.seek(0)
            await tg_send_video_bytes(chat_id, video, filename="seedance.mp4", caption=caption or None,
                                      reply_markup=reply_markup)
        return
    except Exception as e:
        # Last resort: send a plain link
        if not await tg_send_message(chat_id, f"{caption}\n🎬 {video_url}\n(не удалось загрузить напрямую)",
                                     reply_markup=reply_markup):
            raise RuntimeError("Telegram video and link delivery not confirmed") from e


def _parse_progress_seq() -> list[int]:
    seq: list[int] = []
    for part in (PROGRESS_SEQUENCE or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            v = int(part)
            if 1 <= v <= 99:
                seq.append(v)
        except Exception:
            pass
    return seq or [10, 25, 45, 65, 85, 95]


async def handle_job(job: Dict[str, Any], *, nano_pro_receipt=None) -> None:
    """
    Реальные типы job добавляем по одному. Сейчас делаем: type="photosession".
    Ожидаемые поля job:
      - job_id
      - type="photosession"
      - chat_id (int)
      - user_id (int)
      - photo_file_id (str)  # Telegram file_id исходного фото
      - prompt (str)
      - size (optional, default "1024x1024")
      - charge_ref_id (optional)  # для refund при ошибке
    """
    job_type = job.get("type") or job.get("job_type") or "unknown"
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)

    print("JOB:", json.dumps(job, ensure_ascii=False))

    # --- PHOTOSESSION ---
    if job_type == "photosession":
        if not chat_id or not user_id:
            raise RuntimeError("photosession job missing chat_id/user_id")
        photo_file_id = (job.get("photo_file_id") or "").strip()
        prompt = (job.get("prompt") or "").strip()
        size = (job.get("size") or "1024x1024").strip()
        charge_ref_id = (job.get("charge_ref_id") or "").strip()

        if not photo_file_id:
            raise RuntimeError("photosession job missing photo_file_id")
        if not prompt:
            raise RuntimeError("photosession job missing prompt")

        # progress message (edits)
        msg_id = await tg_send_message(chat_id, "⏳ Нейро‑фотосессия: начинаю обработку…")

        stop = asyncio.Event()
        prog_task: Optional[asyncio.Task] = None

        async def _progress_loop() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Нейро‑фотосессия: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop())

        try:
            # ModelArk in your setup expects JSON body with image URLs.
            source_url = await tg_file_url_by_id(photo_file_id)

            # ark_edit_image is defined in main.py
            from main import ark_edit_image  # local import to keep startup light

            out_bytes = await ark_edit_image(
                source_image_bytes=b"",  # unused when source_image_url is provided
                prompt=prompt,
                size=size,
                source_image_url=source_url,
            )

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Нейро‑фотосессия: готово.")
                except Exception:
                    pass

            await moderation.review_bytes(out_bytes, video=False)

            token = await register_dl2k_slot(chat_id, user_id, out_bytes)

            reply_markup = None
            if token:
                reply_markup = {
                    "inline_keyboard": [[
                        {"text": "⬇️ Скачать оригинал 2К", "callback_data": f"dl2k:{token}"}
                    ]]
                }

            await tg_send_photo_bytes(chat_id, out_bytes, caption="✅ Готово", reply_markup=reply_markup)
            return

        except Exception as e:
            err = str(e)[:800]
            print("photosession failed:", err)

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            if charge_ref_id:
                try:
                    from billing_db import refund_photosession_generation
                    refund_photosession_generation(user_id, ref_id=charge_ref_id, error=err)
                except Exception as re_err:
                    print("refund failed:", re_err)

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка нейро‑фотосессии.\n{err}")
                    return
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка нейро‑фотосессии.\n{err}")
            return

    # --- SEEDREAM 4.5 SINGLE IMAGE (queue worker) ---
    elif job_type == "seedream_45_single":
        photo_file_id = (job.get("photo_file_id") or "").strip()
        prompt = (job.get("prompt") or "").strip()
        size = (job.get("size") or "1024x1024").strip()
        charge_ref_id = (job.get("charge_ref_id") or "").strip() or None
        charge_tokens = int(job.get("charge_tokens") or 1)
        seedream_model = str(job.get("seedream_model") or "").strip() or None

        if not chat_id or not user_id:
            raise RuntimeError("seedream_45_single job missing chat_id/user_id")
        if not photo_file_id:
            raise RuntimeError("seedream_45_single job missing photo_file_id")
        if not prompt:
            raise RuntimeError("seedream_45_single job missing prompt")

        msg_id = await tg_send_message(chat_id, "⏳ Seedream 4.5: начинаю обработку…")

        stop = asyncio.Event()
        prog_task: Optional[asyncio.Task] = None

        async def _progress_loop_seedream_single() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Seedream 4.5: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_seedream_single())

        try:
            source_url = await tg_file_url_by_id(photo_file_id)

            from main import ark_edit_image

            out_bytes = await ark_edit_image(
                source_image_bytes=b"",
                prompt=prompt,
                size=size,
                source_image_url=source_url,
                model=seedream_model,
            )

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Seedream 4.5: готово.")
                except Exception:
                    pass

            await moderation.review_bytes(out_bytes, video=False)

            token = await register_dl2k_slot(chat_id, user_id, out_bytes)
            reply_markup = None
            if token:
                reply_markup = {
                    "inline_keyboard": [[
                        {"text": "⬇️ Скачать оригинал 2К", "callback_data": f"dl2k:{token}"}
                    ]]
                }

            await tg_send_photo_bytes(
                chat_id, out_bytes, caption="✅ Готово (Seedream 4.5)",
                reply_markup=await result_keyboard(job, "seedream_45_single", (
                    "prompt", "photo_file_id", "size", "seedream_model",
                ), keyboard=reply_markup),
            )
            return

        except Exception as e:
            err = str(e)[:800]
            print("seedream_45_single failed:", err)

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            try:
                add_tokens(user_id, int(charge_tokens), reason="seedream_45_single_refund", ref_id=charge_ref_id, meta={"error": err[:300]})
            except Exception as refund_err:
                print("seedream_45_single refund failed:", refund_err)

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка Seedream 4.5.\n{err}")
                    return
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка Seedream 4.5.\n{err}")
            return

    # --- TWO PHOTOS / КАРТИНКА+КАРТИНКА (queue worker) ---
    elif job_type == "two_photos":
        prompt = str(job.get("prompt") or "").strip()
        photo1_file_id = str(job.get("photo1_file_id") or "").strip()
        photo2_file_id = str(job.get("photo2_file_id") or "").strip()
        charge_tokens = int(job.get("charge_tokens") or 1)
        charge_ref_id = str(job.get("charge_ref_id") or "").strip() or None
        size = (job.get("size") or "").strip() or None
        seedream_model = str(job.get("seedream_model") or "").strip() or None

        if not chat_id or not user_id:
            raise RuntimeError("two_photos job missing chat_id/user_id")
        if not prompt:
            raise RuntimeError("two_photos job missing prompt")
        if not photo1_file_id or not photo2_file_id:
            raise RuntimeError("two_photos job missing photo1_file_id/photo2_file_id")

        msg_id = await tg_send_message(chat_id, "⏳ Картинка+Картинка: начинаю обработку…")

        stop = asyncio.Event()
        prog_task: Optional[asyncio.Task] = None

        async def _progress_loop_two_photos() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Картинка+Картинка: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_two_photos())

        try:
            url1 = await tg_file_url_by_id(photo1_file_id)
            url2 = await tg_file_url_by_id(photo2_file_id)

            from main import ark_edit_image

            out_bytes = await ark_edit_image(
                source_image_bytes=b"",
                prompt=prompt,
                size=size,
                mask_png_bytes=None,
                source_image_urls=[url1, url2],
                model=seedream_model,
            )

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Картинка+Картинка: готово.")
                except Exception:
                    pass

            await moderation.review_bytes(out_bytes, video=False)

            token = await register_dl2k_slot(chat_id, user_id, out_bytes)
            reply_markup = None
            if token:
                reply_markup = {
                    "inline_keyboard": [[
                        {"text": "⬇️ Скачать оригинал 2К", "callback_data": f"dl2k:{token}"}
                    ]]
                }

            await tg_send_photo_bytes(chat_id, out_bytes, caption="✅ Готово (Картинка+Картинка)", reply_markup=reply_markup)
            return

        except Exception as e:
            err = str(e)[:800]
            print("two_photos failed:", err)

            stop.set()
            if prog_task:
                try:
                    await prog_task
                except Exception:
                    pass

            try:
                add_tokens(user_id, int(charge_tokens), reason="two_photos_refund", ref_id=charge_ref_id, meta={"error": err[:300]})
            except Exception as refund_err:
                print("two_photos refund failed:", refund_err)

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка Картинка+Картинка.\n{err}")
                    return
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка Картинка+Картинка.\n{err}")
            return

    # --- NANO BANANA 2 (queue worker) ---
    elif job_type == "nano_banana_2":
        prompt = str(job.get("prompt") or "").strip()
        photo_file_id = str(job.get("photo_file_id") or "").strip()
        photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
        resolution = str(job.get("resolution") or "2K").strip()
        output_format = str(job.get("output_format") or "jpg").strip()
        aspect_ratio = str(job.get("aspect_ratio") or "").strip() or None
        cost_raw = job.get("cost", 1)
        cost = int(cost_raw if cost_raw is not None else 1)

        if not chat_id or not user_id:
            raise RuntimeError("nano_banana_2 job missing chat_id/user_id")
        if not prompt:
            raise RuntimeError("nano_banana_2 job missing prompt")

        msg_id = await tg_send_message(chat_id, "⏳ Nano Banana 2: начинаю обработку…")

        stop = asyncio.Event()

        async def _progress_loop_nano2() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Nano Banana 2: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_nano2())

        try:
            if photo_file_id:
                out_bytes, ext = await handle_nano_banana_2(
                    b"x",
                    prompt,
                    resolution=resolution,
                    output_format=output_format,
                    aspect_ratio=aspect_ratio,
                    telegram_file_id=photo_file_id,
                )
            else:
                out_bytes, ext = await handle_nano_banana_2(
                    None,
                    prompt,
                    resolution=resolution,
                    output_format=output_format,
                    aspect_ratio=aspect_ratio,
                )

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana 2: готово. Отправляю файл…")
                except Exception:
                    pass

            await moderation.review_bytes(out_bytes, video=False)

            token = await register_dl2k_slot(chat_id, user_id, out_bytes)
            reply_markup = None
            if token:
                reply_markup = {"inline_keyboard": [[{"text": "⬇️ Скачать оригинал 2К", "callback_data": f"dl2k:{token}"}]]}

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana 2: готово")
                except Exception:
                    pass

            await tg_send_photo_bytes(
                chat_id, out_bytes, caption="🍌 Nano Banana 2 — готово",
                reply_markup=await result_keyboard(job, "nano_banana_2", (
                    "prompt", "resolution", "aspect_ratio", "photo_file_id", "photo_file_ids", "output_format",
                ), keyboard=reply_markup),
            )
            return

        except Exception as e:
            err = str(e)[:800]
            print("nano_banana_2 failed:", err)

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            if cost > 0:
                try:
                    add_tokens(user_id, cost, reason="nano_banana_2_refund")
                except Exception:
                    pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка Nano Banana 2.\n{err}")
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка Nano Banana 2.\n{err}")
            return

    # --- NANO BANANA PRO - NEW (KIE queue worker) ---
    elif job_type == "nano_banana_pro_new":
        prompt = str(job.get("prompt") or "").strip()
        photo_file_id = str(job.get("photo_file_id") or "").strip()
        photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
        resolution = str(job.get("resolution") or "2K").strip().upper() or "2K"
        output_format = str(job.get("output_format") or "png").strip()
        aspect_ratio = str(job.get("aspect_ratio") or "").strip() or None
        cost = int(job.get("cost") or (2 if resolution == "4K" else 1))

        if not chat_id or not user_id:
            raise RuntimeError("nano_banana_pro_new job missing chat_id/user_id")
        if not prompt:
            raise RuntimeError("nano_banana_pro_new job missing prompt")

        nbp_billing_user_id = job.get("nbp_billing_user_id")
        nbp_request_id = str(job.get("job_id") or "")
        if nbp_billing_user_id:
            if resolution not in {"1K", "2K"}:
                raise RuntimeError("Invalid Nano Banana Pro billing evidence")
            try:
                claimed = await asyncio.to_thread(
                    nano_banana_pro_billing.claim, nbp_billing_user_id, nbp_request_id, resolution,
                )
            except nano_banana_pro_billing.NanoBananaProPackRevoked:
                if await asyncio.to_thread(
                    nano_banana_pro_billing.refund, nbp_billing_user_id, nbp_request_id, unclaimed_only=True,
                ):
                    await tg_send_message(chat_id, "За пакет 1K вернули оплату. Генерация отменена.")
                return
            if not claimed:
                return
        try:
            msg_id = await tg_send_message(chat_id, "⏳ Nano Banana Pro - NEW: начинаю обработку…")
        except Exception:
            if nbp_billing_user_id:
                await asyncio.to_thread(nano_banana_pro_billing.refund, nbp_billing_user_id, nbp_request_id)
            raise

        stop = asyncio.Event()

        async def _progress_loop_nano_new() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Nano Banana Pro - NEW: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_nano_new())

        delivery_started = False
        try:
            out_bytes, ext = await handle_nano_banana_pro_new(
                prompt,
                telegram_file_id=photo_file_id or None,
                telegram_file_ids=photo_file_ids,
                resolution=resolution,
                output_format=output_format,
                aspect_ratio=aspect_ratio,
                require_toapis=bool(nbp_billing_user_id),
            )

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana Pro - NEW: готово. Отправляю файл…")
                except Exception:
                    pass

            await moderation.review_bytes(out_bytes, video=False)

            token = await register_dl2k_slot(chat_id, user_id, out_bytes)
            reply_markup = None
            if token:
                dl_label = "⬇️ Скачать оригинал 4К" if resolution == "4K" else "⬇️ Скачать оригинал 2К"
                reply_markup = {"inline_keyboard": [[{"text": dl_label, "callback_data": f"dl2k:{token}"}]]}

            delivery_started = True
            message_id = await tg_send_photo_bytes(
                chat_id,
                out_bytes,
                caption="🍌 Nano Banana Pro - NEW — готово",
                reply_markup=await result_keyboard(job, "nano_banana_pro_new", (
                    "prompt", "resolution", "aspect_ratio", "photo_file_id", "photo_file_ids",
                ), keyboard=reply_markup),
                filename=f"nano_banana_pro_new.{ext or 'jpg'}",
                mime_type=_image_mime_type(ext or 'jpg'),
                allow_fallback=nano_pro_receipt is None,
            )

            if nano_pro_receipt:
                if not message_id:
                    raise RuntimeError("Missing Telegram delivery receipt")
                await nano_pro_receipt(message_id)

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana Pro - NEW: готово")
                except Exception:
                    pass
            return

        except Exception as e:
            if delivery_started and nano_pro_receipt:
                raise
            err = str(e)[:800]
            print("nano_banana_pro_new failed:", err)

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            try:
                if nbp_billing_user_id:
                    await asyncio.to_thread(nano_banana_pro_billing.refund, nbp_billing_user_id, nbp_request_id)
                else:
                    add_tokens(user_id, cost, reason="nano_banana_pro_new_refund")
            except Exception:
                pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка Nano Banana Pro - NEW.\n{err}")
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка Nano Banana Pro - NEW.\n{err}")
            return

    # --- NANO BANANA PRO (queue worker) ---
    elif job_type == "nano_banana_pro":
        prompt = str(job.get("prompt") or "").strip()
        photo_file_id = str(job.get("photo_file_id") or "").strip()
        photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
        resolution = str(job.get("resolution") or "2K").strip()
        output_format = str(job.get("output_format") or "jpg").strip()
        aspect_ratio = str(job.get("aspect_ratio") or "").strip() or None
        safety_level = str(job.get("safety_level") or "high").strip()
        cost = int(job.get("cost") or 2)

        if not chat_id or not user_id:
            raise RuntimeError("nano_banana_pro job missing chat_id/user_id")
        if not prompt:
            raise RuntimeError("nano_banana_pro job missing prompt")

        # progress message (edits)
        msg_id = await tg_send_message(chat_id, "⏳ Nano Banana Pro: начинаю обработку…")

        stop = asyncio.Event()

        async def _progress_loop_nano() -> None:
            if not msg_id:
                return
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Nano Banana Pro: обработка… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_nano())

        try:
            # If photo_file_id is present -> Image→Image. Else -> Text→Image.
            if photo_file_id:
                out_bytes, ext = await handle_nano_banana_pro(
                    b"x",  # non-empty -> i2i branch
                    prompt,
                    resolution=resolution,
                    output_format=output_format,
                    aspect_ratio=aspect_ratio,
                    safety_level=safety_level,
                    telegram_file_id=photo_file_id,
                )
            else:
                out_bytes, ext = await handle_nano_banana_pro(
                    None,
                    prompt,
                    resolution=resolution,
                    output_format=output_format,
                    aspect_ratio=aspect_ratio,
                    safety_level=safety_level,
                )

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana Pro: готово. Отправляю файл…")
                except Exception:
                    pass

            # Register download slot in main to keep old UX: photo + inline button "Скачать оригинал 2К"
            await moderation.review_bytes(out_bytes, video=False)
            token = await register_dl2k_slot(chat_id, user_id, out_bytes)
            reply_markup = None
            if token:
                reply_markup = {"inline_keyboard": [[{"text": "⬇️ Скачать оригинал 2К", "callback_data": f"dl2k:{token}"}]]}

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Nano Banana Pro: готово")
                except Exception:
                    pass

            await tg_send_photo_bytes(
                chat_id, out_bytes, caption="🍌 Nano Banana Pro — готово",
                reply_markup=await result_keyboard(job, "nano_banana_pro", (
                    "prompt", "resolution", "aspect_ratio", "photo_file_id", "photo_file_ids", "safety_level",
                ), keyboard=reply_markup),
            )
            return

        except Exception as e:
            err = str(e)[:800]
            print("nano_banana_pro failed:", err)

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            # refund: return tokens back (simple add_tokens)
            try:
                add_tokens(user_id, cost, reason="nano_banana_pro_refund")
            except Exception:
                pass

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"❌ Ошибка Nano Banana Pro.\n{err}")
                except Exception:
                    pass
            await tg_send_message(chat_id, f"❌ Ошибка Nano Banana Pro.\n{err}")
            return

    elif job_type == "seedance_extend":
        prompt = str(job.get("prompt") or "").strip()
        duration = int(job.get("duration") or 5)
        parent_task_id = str(job.get("extend_from_task_id") or "").strip() or None
        charge_tokens = int(job.get("charge_tokens") or 0)
        task_id: Optional[str] = None

        if not chat_id or not user_id:
            raise RuntimeError("seedance_extend job missing chat_id/user_id")
        if not parent_task_id:
            raise RuntimeError("seedance_extend job missing extend_from_task_id")
        if not prompt:
            raise RuntimeError("seedance_extend job missing prompt")

        # переиспользуем существующую ветку seedance_video:
        # просто превращаем extend job в обычный seedance_video с parent_task_id
        job = {
            "job_id": job.get("job_id"),
            "type": "seedance_video",
            "chat_id": chat_id,
            "user_id": user_id,
            "prompt": prompt,
            "duration": duration,
            "parent_task_id": parent_task_id,
            "charge_tokens": charge_tokens,
            "charge_ref_id": job.get("charge_ref_id"),
            "service_mode": str(job.get("service_mode") or "public").strip() or "public",
        }

        return await handle_job(job)
        
# --- SEEDANCE 2 (PiAPI) --- 
    elif job_type == "seedance_video":
        prompt = str(job.get("prompt") or "").strip()
        provider_kind = str(job.get("provider_kind") or "seedance").strip() or "seedance"
        seedance_model = str(job.get("seedance_model") or "").strip()
        task_type = str(job.get("task_type") or ("seedance-2" if provider_kind == "seedance_kie" else "seedance-2-preview")).strip()
        duration = int(job.get("duration") or 5)
        aspect_ratio = str(job.get("aspect_ratio") or "16:9").strip()
        image_file_ids = job.get("image_file_ids") or []
        parent_task_id = str(job.get("parent_task_id") or "").strip() or None
        service_mode = str(job.get("service_mode") or "public").strip() or "public"

        charge_tokens = int(job.get("charge_tokens") or 0)
        charge_ref_id = str(job.get("charge_ref_id") or job.get("job_id") or "").strip()
        task_id: Optional[str] = None
        use_seedance_kie = provider_kind == "seedance_kie" or seedance_model == "seedance-kie-mini" or task_type == "seedance-2-mini"
        toapis_job_id = str(job.get("job_id") or "") if job.get("seedance_backend") == "toapis" else ""
        toapis_options = {"toapis_job_id": toapis_job_id} if toapis_job_id else {}
        if toapis_job_id and await seedance_standard_toapis.delivery_complete(toapis_job_id):
            return

        if not chat_id or not user_id:
            raise RuntimeError("seedance_video job missing chat_id/user_id")
        if not parent_task_id and not prompt:
            raise RuntimeError("seedance_video job missing prompt")

        msg_id = await _seedance_progress_message(job, chat_id, toapis_job_id)

        stop = asyncio.Event()

        async def _progress_loop_seedance() -> None:
            if not msg_id:
                return
            if toapis_job_id and await seedance_standard_toapis.recorded_task(toapis_job_id):
                return  # A replay may be looking at an already-delivered video.
            seq = _parse_progress_seq()
            i = 0
            while not stop.is_set():
                pct = seq[min(i, len(seq) - 1)]
                i += 1
                try:
                    await tg_edit_message_text(chat_id, msg_id, f"⏳ Seedance: в очереди/генерация… {pct}%")
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop.wait(), timeout=max(2.0, SEEDANCE_POLL_SEC))
                except asyncio.TimeoutError:
                    continue

        prog_task = asyncio.create_task(_progress_loop_seedance())
        recovery_key = None
        recovery_lock = None
        recovery_redis = None
        recovery_heartbeat = None

        try:
            if use_seedance_kie:
                job_mode = str(job.get("mode") or "").strip().lower()
                accepted_toapis_id = await seedance_standard_toapis.recorded_task(toapis_job_id) if toapis_job_id else None
                video_file_ids = job.get("video_file_ids") or []
                audio_file_ids = job.get("audio_file_ids") or []

                with ExitStack() as staged:
                    async def collect(ids, limit, *, audio=False):
                        refs = []
                        # Reuse downloads within one job and media type only.
                        by_id = {}
                        if not isinstance(ids, list):
                            return refs
                        for fid in ids[:limit]:
                            if not isinstance(fid, str) or not fid.strip():
                                continue
                            fid = fid.strip()
                            if fid in by_id:
                                refs.append(by_id[fid])
                                continue
                            stream = staged.enter_context(tempfile.TemporaryFile(mode="w+b"))
                            if not await tg_download_file_to_stream(fid, stream):
                                continue
                            if audio:
                                raw = _normalize_seedance_kie_audio_ref(stream.read())
                                stream.seek(0)
                                stream.truncate(0)
                                stream.write(raw)
                                del raw
                            stream.seek(0)
                            by_id[fid] = StagedReference(stream)
                            refs.append(by_id[fid])
                        return refs

                    reference_images = [] if accepted_toapis_id else await collect(image_file_ids, 7)
                    reference_videos = [] if accepted_toapis_id else await collect(video_file_ids, 3)
                    reference_audios = [] if accepted_toapis_id else await collect(audio_file_ids, 3, audio=True)

                    if not seedance_model:
                        if task_type == "seedance-2-mini":
                            seedance_model = "seedance-kie-mini"
                        else:
                            seedance_model = "seedance-kie-480p" if task_type == "seedance-2-fast" else "seedance-kie-720p"

                    async def _remember_seedance_kie_task_id(created_task_id: str) -> None:
                        nonlocal task_id, recovery_key, recovery_lock, recovery_redis, recovery_heartbeat
                        task_id_text = str(created_task_id or "").strip()
                        if task_id_text:
                            task_id = task_id_text
                            if toapis_job_id:
                                if charge_ref_id and charge_tokens > 0:
                                    linked = await asyncio.to_thread(record_seedance_kie_task_id, charge_ref_id, task_id)
                                    if not linked:
                                        raise seedance_standard_toapis.ToAPIsPending("ToAPIs task ledger link is pending")
                                staged.close()
                                return
                            recovery_redis = await get_redis(queue_name=GEN_QUEUE_NAME)
                            key = f"{_seedance_recovery_prefix()}{task_id}"
                            lock = recovery_redis.lock(
                                _seedance_delivery_lock_key(task_id),
                                timeout=180,
                                thread_local=False,
                            )
                            if not await lock.acquire(blocking=False):
                                raise RuntimeError("Seedance KIE task already has a delivery owner")
                            recovery_key, recovery_lock = key, lock
                            recovery_heartbeat = asyncio.create_task(_renew_seedance_delivery_lock(lock))
                            await recovery_redis.set(key, json.dumps({
                                "task_id": task_id,
                                "chat_id": chat_id,
                                "charge_ref_id": charge_ref_id,
                                "user_id": user_id,
                                "charge_tokens": charge_tokens,
                                "model": seedance_model or "seedance-2.0",
                                "duration_sec": duration,
                                "repeat_job": {name: job[name] for name in (*_SEEDANCE_KIE_REPEAT_FIELDS,
                                    "job_id", "user_id", "chat_id", "provider_kind") if name in job}
                                if job.get("job_id") else None,
                            }))
                            if charge_ref_id and charge_tokens > 0:
                                linked = await asyncio.to_thread(record_seedance_kie_task_id, charge_ref_id, task_id)
                                if not linked:
                                    raise RuntimeError("Seedance KIE could not link the task to its original debit")

                        staged.close()  # Uploads finished before provider polling.

                    if accepted_toapis_id:
                        await _remember_seedance_kie_task_id(accepted_toapis_id)
                        generation = seedance_standard_toapis.resume(accepted_toapis_id, model=seedance_model)
                    elif job_mode == "omni_reference" or reference_videos or reference_audios:
                        generation = run_seedance_kie_omni_reference(
                            user_id=int(user_id),
                            model=seedance_model,
                            prompt=prompt,
                            duration=duration,
                            aspect_ratio=aspect_ratio,
                            on_task_id=_remember_seedance_kie_task_id,
                            reference_images=reference_images,
                            reference_videos=reference_videos,
                            reference_audios=reference_audios,
                            **toapis_options,
                        )
                    elif reference_images:
                        # Image→Video: first image = first_frame_url, second image = last_frame_url.
                        generation = run_seedance_kie_image_to_video(
                            user_id=int(user_id),
                            model=seedance_model,
                            prompt=prompt,
                            duration=duration,
                            aspect_ratio=aspect_ratio,
                            on_task_id=_remember_seedance_kie_task_id,
                            start_frame=reference_images[0],
                            last_frame=reference_images[1] if len(reference_images) > 1 else None,
                            reference_images=None,
                            reference_audios=None,
                            **toapis_options,
                        )
                    else:
                        generation = run_seedance_kie_text_to_video(
                            model=seedance_model,
                            prompt=prompt,
                            duration=duration,
                            aspect_ratio=aspect_ratio,
                            on_task_id=_remember_seedance_kie_task_id,
                            **toapis_options,
                        )

                    url = await generation
                url = workspace_storage_public_url(url)
                stop.set()
                try:
                    await prog_task
                except Exception:
                    pass

                if msg_id and not toapis_job_id:
                    try:
                        await tg_edit_message_text(chat_id, msg_id, "✅ Seedance 2.0: готово. Отправляю видео…")
                    except Exception:
                        pass

                if recovery_lock is not None and not await recovery_lock.owned():
                    return  # The recovery sweep now owns delivery.
                from video_voiceover import telegram_result_keyboard

                markup = await telegram_result_keyboard(
                    chat_id=chat_id, user_id=user_id, job_id=toapis_job_id or task_id,
                    video_url=url, provider="toapis" if toapis_job_id else "kie",
                    model=seedance_model or "seedance-2.0", duration_sec=duration,
                )
                markup = await _seedance_kie_repeat_keyboard(job, keyboard=markup)
                options = {"reply_markup": markup} if markup else {}
                if toapis_job_id:
                    await _edit_seedance_video(chat_id, msg_id, url, **options)
                    await seedance_standard_toapis.delivery_complete(toapis_job_id, mark=True)
                    return
                try:
                    await tg_send_video_from_url(chat_id, url, caption="🎬 Seedance 2.0 видео", **options)
                except Exception:
                    if not await tg_send_message(chat_id, f"✅ Seedance 2.0 готово!\n🎬 {url}", **options):
                        raise RuntimeError("Telegram link delivery not confirmed")
                if recovery_key:
                    await recovery_redis.delete(recovery_key)
                return

            # Preview / legacy path
            image_urls: Optional[list[str]] = None
            piapi_image_limit = 2 if task_type == "seedance-2-mini" else 9
            if isinstance(image_file_ids, list) and image_file_ids:
                image_urls = []
                for fid in image_file_ids[:piapi_image_limit]:
                    if not isinstance(fid, str) or not fid.strip():
                        continue
                    try:
                        b, ext = await tg_download_file_bytes(fid.strip())
                        public_url = await supabase_upload_public_bytes(b, ext=ext)
                        image_urls.append(public_url)
                    except Exception as e:
                        print("Seedance: failed to build Supabase public image_url:", e)

            await moderation.review_input(prompt, image_urls=image_urls or ())
            created = await _piapi_seedance_create_task(
                task_type=task_type,
                prompt=prompt if not parent_task_id else (job.get("prompt") if job.get("prompt") is not None else None),
                duration=duration if not parent_task_id else (job.get("duration") if job.get("duration") is not None else None),
                aspect_ratio=aspect_ratio if not parent_task_id else (job.get("aspect_ratio") if job.get("aspect_ratio") is not None else None),
                image_urls=image_urls,
                parent_task_id=parent_task_id,
                service_mode=service_mode,
                resolution="720p" if task_type == "seedance-2-mini" else None,
            )

            if isinstance(created, dict):
                task_id = (created.get('task_id') or ((created.get('data') or {}).get('task_id')))

            if not task_id:
                raise RuntimeError(f"Seedance: PiAPI didn't return task_id: {json.dumps(created, ensure_ascii=False)[:800]}")

            done = await _piapi_seedance_wait(task_id, timeout_s=SEEDANCE_TIMEOUT_SEC, poll_s=SEEDANCE_POLL_SEC)

            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            st = _seedance_status_lower(done)
            if st == "failed":
                err = (done.get('error') or {}) if isinstance(done, dict) else {}
                if (not err) and isinstance(done.get('data'), dict):
                    err = (done.get('data') or {}).get('error') or {}
                msg = ""
                if isinstance(err, dict):
                    msg = str(err.get("message") or "")
                raise RuntimeError(msg or "Seedance task failed")

            url = _seedance_extract_output_url(done)
            if not url:
                raise RuntimeError("Seedance completed but no output url")
            await moderation.review_delivery(url)

            if msg_id:
                try:
                    await tg_edit_message_text(chat_id, msg_id, "✅ Seedance: готово. Отправляю видео…")
                except Exception:
                    pass

            try:
                await tg_send_video_from_url(chat_id, url, caption="🎬 Seedance видео")
            except Exception:
                await tg_send_message(chat_id, f"✅ Seedance готово!\n🎬 {url}")

            if task_type != "seedance-2-mini":
                await tg_send_message(
                    chat_id,
                    "Продолжить сцену?",
                    reply_markup=_seedance_continue_kb(task_id),
                )

            return

        except Exception as e:
            stop.set()
            try:
                await prog_task
            except Exception:
                pass

            recovered = False
            recovery_error = None
            if toapis_job_id and isinstance(e, seedance_standard_toapis.ToAPIsPending):
                raise
            if toapis_job_id and task_id and not isinstance(e, seedance_standard_toapis.ToAPIsFailed):
                raise seedance_standard_toapis.ToAPIsPending("ToAPIs delivery still needs confirmation") from e
            if recovery_lock is not None and not await recovery_lock.owned():
                return
            if use_seedance_kie and not toapis_job_id and task_id and not isinstance(e, SeedanceKieTaskFailed):
                if recovery_key:
                    from kie_video_delivery import enabled as kie_recovery_enabled

                    if kie_recovery_enabled():
                        # The persisted task is retried by the moderation-aware recovery loop.
                        return
                try:
                    from seedance_kie import resume_seedance_kie_task
                    recovered_url = await resume_seedance_kie_task(task_id)
                    recovered_url = workspace_storage_public_url(recovered_url)
                    markup = await _seedance_kie_repeat_keyboard(job)
                    options = {"reply_markup": markup} if markup else {}
                    try:
                        await tg_send_video_from_url(chat_id, recovered_url, **options)
                    except Exception:
                        if not await tg_send_message(chat_id, recovered_url, **options):
                            raise RuntimeError("Recovered video delivery not confirmed")
                    recovered = True
                except Exception as recovery_exc:
                    recovery_error = recovery_exc
                    print(f"Seedance KIE recovery failed: {recovery_exc}")

            if (not use_seedance_kie) and task_id and not isinstance(e, moderation.VideoModerationDenied):
                print(f"Seedance: exception after task creation, trying recovery task_id={task_id}: {e}")
                for _ in range(max(0, SEEDANCE_RECOVERY_CHECKS)):
                    try:
                        recovered_resp = await _piapi_seedance_get_task_with_retry(
                            task_id,
                            retries=SEEDANCE_GET_RETRIES,
                            delay_s=SEEDANCE_GET_RETRY_DELAY_SEC,
                        )
                        recovered_status = _seedance_status_lower(recovered_resp)
                        if recovered_status == "completed":
                            recovered_url = _seedance_extract_output_url(recovered_resp)
                            if recovered_url:
                                await moderation.review_delivery(recovered_url)
                                try:
                                    if msg_id:
                                        await tg_edit_message_text(chat_id, msg_id, "✅ Seedance: восстановил задачу после сбоя. Отправляю видео…")
                                except Exception:
                                    pass
                                try:
                                    await tg_send_video_from_url(chat_id, recovered_url, caption="🎬 Seedance видео")
                                except Exception:
                                    await tg_send_message(chat_id, f"✅ Seedance готово!\n🎬 {recovered_url}")
                                if task_type != "seedance-2-mini":
                                    await tg_send_message(
                                        chat_id,
                                        "Продолжить сцену?",
                                        reply_markup=_seedance_continue_kb(task_id),
                                    )
                                recovered = True
                                break
                        if recovered_status == "failed":
                            break
                    except Exception as recovery_exc:
                        recovery_error = recovery_exc
                        if isinstance(recovery_exc, moderation.VideoModerationDenied):
                            break
                    await asyncio.sleep(max(1.0, SEEDANCE_RECOVERY_DELAY_SEC))

            if recovered:
                if recovery_key:
                    await recovery_redis.delete(recovery_key)
                return

            final_error = str(e)
            if task_id:
                final_error += f"\nTask ID: {task_id}"
            if recovery_error:
                final_error += f"\nRecovery check: {recovery_error}"

            if use_seedance_kie and not toapis_job_id and task_id and not isinstance(e, SeedanceKieTaskFailed) and not isinstance(recovery_error, SeedanceKieTaskFailed):
                # A known provider task may still succeed; do not refund an ambiguous outcome.
                print(f"Seedance KIE unresolved task_id={task_id}; manual reconciliation required")
                try:
                    await tg_send_message(chat_id, f"Seedance: результат требует проверки. Обратитесь в поддержку. Task ID: {task_id}")
                except Exception:
                    pass
                return

            detail = moderation.failure_reason(recovery_error or e) or moderation.failure_reason(e)
            if detail and charge_tokens > 0:
                await asyncio.to_thread(
                    moderation.refund_legacy_denial, add_tokens, user_id, int(charge_tokens),
                    reason="seedance_video_refund", ref_id=charge_ref_id,
                    meta={"task_id": task_id or "", "stage": "moderation_denied"},
                )
                final_error = await moderation.telegram_refund_notice(detail, charge_tokens, user_id)
            elif detail:
                final_error = detail
            elif charge_tokens > 0:
                try:
                    add_tokens(
                        user_id,
                        int(charge_tokens),
                        reason="seedance_video_refund",
                        ref_id=charge_ref_id or None,
                        meta={"error": final_error[:300], "task_id": task_id or ""},
                    )
                except TypeError:
                    try:
                        add_tokens(user_id, int(charge_tokens), reason="seedance_video_refund")
                    except Exception:
                        pass

            try:
                await tg_send_message(chat_id, f"❌ Seedance: ошибка генерации.\n{final_error}")
            except Exception:
                pass
            return
        finally:
            if recovery_heartbeat is not None:
                recovery_heartbeat.cancel()
                await asyncio.gather(recovery_heartbeat, return_exceptions=True)
            if recovery_lock is not None:
                try:
                    await recovery_lock.release()
                except Exception as exc:
                    print(f"Seedance KIE delivery lock release failed: {type(exc).__name__}")

    # --- Default / unknown type ---
    else:
        print(f"Gen worker: unsupported job type={job_type} job_id={job.get('job_id')}")
        return




def _seedance_recovery_prefix() -> str:
    return f"nabex:{GEN_QUEUE_NAME}:seedance-kie-delivery:"


def _seedance_delivery_lock_key(task_id: str) -> str:
    return f"nabex:{GEN_QUEUE_NAME}:seedance-kie-delivery-lock:{task_id}"


async def _renew_seedance_delivery_lock(lock) -> None:
    while True:
        await asyncio.sleep(45)
        await lock.extend(180, replace_ttl=True)


async def recover_seedance_deliveries() -> None:
    from seedance_kie import SeedanceKieTaskFailed, resume_seedance_kie_task

    redis = await get_redis(queue_name=GEN_QUEUE_NAME)
    async for key in redis.scan_iter(match=f"{_seedance_recovery_prefix()}*"):
        task_id = key.removeprefix(_seedance_recovery_prefix())
        lock = redis.lock(_seedance_delivery_lock_key(task_id), timeout=180)
        if not await lock.acquire(blocking=False):
            continue
        try:
            raw = await redis.get(key)
            if not raw:
                continue
            pending = json.loads(raw)
            from kie_video_delivery import already_queued, enabled as kie_recovery_enabled, queue_result

            if kie_recovery_enabled():
                chat_id = int(pending.get("chat_id") or 0)
                user_id = int(pending.get("user_id") or chat_id)
                if chat_id <= 0 or user_id <= 0 or "charge_tokens" not in pending:
                    raise ValueError("KIE recovery has no confirmed request identity")
                if str(pending.get("task_id") or "") != task_id:
                    raise ValueError("KIE recovery task does not match its queue record")
                recovered_job = {**pending, "chat_id": chat_id, "user_id": user_id,
                                 "job_id": pending.get("job_id") or task_id}
                if not await already_queued(recovered_job):
                    url = await asyncio.wait_for(
                        resume_seedance_kie_task(task_id, review_output=False), timeout=60,
                    )
                    if not await queue_result(
                        recovered_job, url, refund_reason="seedance_video_refund", caption="Seedance 2.0 видео",
                    ):
                        raise RuntimeError("Recovered KIE video was not handed to moderation")
                await redis.delete(key)
                continue
            url = await asyncio.wait_for(resume_seedance_kie_task(pending["task_id"]), timeout=60)
            url = workspace_storage_public_url(url)
            markup = None
            if pending.get("user_id") == pending["chat_id"]:
                from video_voiceover import telegram_result_keyboard

                markup = await telegram_result_keyboard(
                    chat_id=pending["chat_id"], user_id=pending["user_id"], job_id=pending["task_id"],
                    video_url=url, provider="kie", model=pending.get("model", "seedance-2.0"),
                    duration_sec=pending.get("duration_sec"),
                )
            if repeat_job := pending.get("repeat_job"):
                markup = await _seedance_kie_repeat_keyboard(repeat_job, keyboard=markup)
            options = {"reply_markup": markup} if markup else {}
            try:
                await asyncio.wait_for(tg_send_video_from_url(pending["chat_id"], url, **options), timeout=60)
            except Exception:
                if not await asyncio.wait_for(tg_send_message(pending["chat_id"], url, **options), timeout=30):
                    continue
            await redis.delete(key)
        except SeedanceKieTaskFailed as exc:
            if (isinstance(exc.__cause__, moderation.VideoModerationDenied)
                    and pending.get("charge_ref_id") and int(pending.get("charge_tokens") or 0) > 0):
                await asyncio.to_thread(
                    moderation.refund_legacy_denial, add_tokens, int(pending["user_id"]),
                    int(pending["charge_tokens"]), reason="seedance_video_refund",
                    ref_id=pending["charge_ref_id"], meta={"task_id": task_id, "stage": "moderation_denied"},
                )
                note = await moderation.telegram_refund_notice(
                    moderation.failure_reason(exc) or str(exc),
                    int(pending["charge_tokens"]), int(pending["user_id"]),
                )
                await tg_send_message(int(pending["chat_id"]), f"❌ {note}")

            # Retain the record for billing reconciliation and stop automatic video retries.
            await redis.rename(key, f"nabex:{GEN_QUEUE_NAME}:seedance-kie-failed:{pending['task_id']}")
        except Exception as exc:
            print(f"Seedance KIE pending delivery: {type(exc).__name__}")
        finally:
            await lock.release()


async def _seedance_recovery_loop(control: GenQueueControl, activity: WorkerActivity) -> None:
    while True:
        activity.recovery_active = True
        try:
            if not await control.recovery_paused():
                await recover_seedance_deliveries()
        except Exception as exc:
            print(f"Seedance KIE recovery sweep failed: {type(exc).__name__}")
        finally:
            activity.recovery_active = False
        await asyncio.sleep(30)


async def _publish_activity(control: GenQueueControl, worker_id: str, activity: WorkerActivity) -> None:
    while True:
        try:
            await control.publish(worker_id, activity)
        except (RedisConnectionError, RedisTimeoutError) as exc:
            print(f"Gen worker activity update failed: {type(exc).__name__}", flush=True)
        await asyncio.sleep(2)


@asynccontextmanager
async def admit_provider_job(control, activity, capacity):
    async with capacity:
        # Count the claim itself so a pause cannot acknowledge a drain
        # while a pre-pause Redis read is still able to return a job.
        activity.active_jobs += 1
        try:
            yield not await control.recovery_paused()
        finally:
            activity.active_jobs -= 1


async def consume_toapis_queues(control, activity, capacity):
    await seedance_standard_toapis.consume(
        (seedance_standard_toapis.WEB_QUEUE, seedance_standard_toapis.TELEGRAM_QUEUE),
        _handle_toapis_job, admission=lambda: admit_provider_job(control, activity, capacity),
    )


async def run_generation_worker() -> None:
    import video_voiceover
    from magi2_workspace import export_queue_enabled

    control = GenQueueControl(await get_redis(queue_name=GEN_QUEUE_NAME), GEN_QUEUE_NAME)
    activity = WorkerActivity()
    worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:12]}"
    recovery = asyncio.create_task(_seedance_recovery_loop(control, activity))
    reporter = asyncio.create_task(_publish_activity(control, worker_id, activity))
    capacity = asyncio.Semaphore(MAX_CONCURRENCY)
    toapis = asyncio.create_task(consume_toapis_queues(control, activity, capacity)) if any(
        os.getenv(key) for key in ("TOAPIS_SEEDANCE_KEY", "TOAPIS_SEEDANCE_FAST_KEY", "TOAPIS_SEEDANCE25_KEY", "TOAPIS_MAGI2_KEY")
    ) else None
    from video_dubbing import QUEUE_NAME as dubbing_queue
    from seed_audio_toapis import KEY_ENV as dubbing_key

    dubbing = asyncio.create_task(seedance_standard_toapis.consume(
        dubbing_queue,
        _handle_dubbing_job,
        admission=lambda: admit_provider_job(control, activity, capacity),
    )) if os.getenv(dubbing_key, "").strip() else None
    voiceover = asyncio.create_task(seedance_standard_toapis.consume(
        video_voiceover.QUEUE,
        video_voiceover.process,
        admission=lambda: admit_provider_job(control, activity, capacity),
    )) if video_voiceover.enabled() else None
    export = None
    if export_queue_enabled():
        from worker_magi2_export import consume_exports

        export_capacity = asyncio.Semaphore(1)
        export = asyncio.create_task(consume_exports(
            _deliver_magi2_telegram,
            admission=lambda: admit_provider_job(control, activity, export_capacity),
        ))
    from kie_video_delivery import consume as consume_kie_recovery, enabled as kie_recovery_enabled

    kie_recovery = asyncio.create_task(consume_kie_recovery()) if kie_recovery_enabled() else None
    try:
        await worker_loop(control, activity, capacity=capacity)
    finally:
        tasks = [task for task in (recovery, reporter, toapis, export, dubbing, voiceover, kie_recovery) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _handle_dubbing_job(job: Dict[str, Any], queue_name: str) -> None:
    from seed_audio_toapis import read_subtitles
    from video_dubbing import JOB_KIND, process
    from video_dubbing_telegram import deliver

    async def send_subtitles(chat_id, url):
        return await tg_send_document_bytes(chat_id, await read_subtitles(url), filename="subtitles.srt")

    async def deliver_files(row):
        await deliver(row, tg_send_message, tg_send_video_from_url, send_subtitles)

    if job.get("kind") == JOB_KIND:
        await process(job["job_id"], deliver_files)


async def _handle_toapis_job(job: Dict[str, Any], queue_name: str) -> None:
    if queue_name == seedance_standard_toapis.WEB_QUEUE and job.get("kind") == "workspace_magi2_video_run":
        from magi2_workspace import process

        deferred = await process(job)
        if not deferred and job.get("telegram_chat_id") is not None:
            await _deliver_magi2_telegram(job)
        return
    if job.get("provider") == "seedance25" or job.get("provider_kind") == "seedance25":
        if job.get("seedance_backend") != "toapis":
            raise ValueError("Unexpected backend for queued Seedance 2.5 job")
        from worker_redactor import _handle_seedance25_with_slot

        await _handle_seedance25_with_slot(job)
        return
    if queue_name == seedance_standard_toapis.WEB_QUEUE:
        from app.services.workspace_worker_jobs import process_workspace_video_job

        await process_workspace_video_job(job)
    else:
        await handle_job(job)


async def _deliver_magi2_telegram(job: Dict[str, Any]) -> None:
    is_magi25 = job.get("model") == "magi-2.5"
    label = "MAGI‑2.5" if is_magi25 else "MAGI‑2"
    filename = "magi2-5.mp4" if is_magi25 else "magi2.mp4"
    if job.get("model") == "muse-video-2":
        label, filename = "Muse Video 2", "muse-video-2.mp4"
    from pathlib import Path
    from app.routers import web_workspace_api as workspace
    from billing_db import get_balance
    from video_voiceover import result_keyboard

    chat_id = int(job["telegram_chat_id"])
    if chat_id <= 0 or chat_id != int(job["user_id"]):
        raise ValueError("MAGI-2 Telegram destination does not match the job owner")
    generation_id = job["generation_id"]
    if await seedance_standard_toapis.delivery_complete(generation_id):
        return
    row = workspace.get_workspace_generation_row(chat_id, generation_id)
    if row and row["status"] == "completed" and row.get("storage_path"):
        options = await magi2_completed_markup(
            chat_id, generation_id, job.get("telegram_repeat_draft"), keyboard=result_keyboard(generation_id),
        )
        access = workspace._build_workspace_video_access_urls(
            storage_path=row["storage_path"], fallback_url=None, expires_in=86400,
        )
        url = access["signed_url"]
        if not url:
            # Recover the already completed provider task. Do not submit or bill again.
            from magi2_workspace import _archive_exact_video

            model = str(row.get("model") or job.get("model") or "magi-2")
            task_id = str(row.get("task_id") or "")
            if not task_id or model != str(job.get("model") or "magi-2"):
                raise RuntimeError("The archived video cannot be matched to its original task")
            if workspace.supabase is None:
                raise RuntimeError("The archive storage is unavailable")
            try:
                confirm = await asyncio.to_thread(
                    workspace.supabase.storage.from_(workspace._WORKSPACE_VIDEOS_BUCKET).create_signed_url,
                    row["storage_path"], 86400,
                )
                url = workspace._absolutize_supabase_url(workspace._extract_storage_signed_url(confirm))
                if not url:
                    raise RuntimeError("The archive did not return a usable signed URL")
            except Exception as exc:
                detail = exc.args[0] if exc.args else None
                if not isinstance(detail, dict) or detail.get("error") != "not_found":
                    raise
        if not url:
            source = await seedance_standard_toapis.resume(task_id, model=model)
            await _archive_exact_video(
                workspace, chat_id, generation_id, source, int(row["duration_sec"]),
                str(row["resolution"]), **({"require_audio": True} if model == "muse-video-2" else {}),
            )
            row = workspace.get_workspace_generation_row(chat_id, generation_id)
            if row and row["status"] == "completed":
                url = workspace._build_workspace_video_access_urls(
                    storage_path=row.get("storage_path"), fallback_url=None, expires_in=86400,
                )["signed_url"]
            if not url:
                raise RuntimeError("The restored video has no signed download URL")
        size = int(row.get("file_size_bytes") or 0)
        if 0 < size < 50_000_000:
            path, downloaded_bytes, _ = await workspace._download_video_to_tempfile(url)
            try:
                if downloaded_bytes >= 50_000_000:
                    if not await tg_send_message(chat_id, f"🎬 {label} готово. Скачать MP4: {url}", **options):
                        raise RuntimeError("Telegram did not confirm the MAGI-2 link")
                else:
                    with Path(path).open("rb") as content:
                        await tg_send_video_bytes(
                            chat_id, content, filename=filename, caption=f"🎬 {label} готово", **options,
                        )
            finally:
                Path(path).unlink(missing_ok=True)
        elif not await tg_send_message(chat_id, f"🎬 {label} готово. Скачать MP4: {url}", **options):
            raise RuntimeError("Telegram did not confirm the MAGI-2 link")
    elif row and row["status"] == "failed":
        balance = await asyncio.to_thread(get_balance, chat_id)
        message = row.get("error_message") or f"{label} завершился с ошибкой."
        if not await tg_send_message(chat_id, f"{message}\nБаланс NABEX: {balance} ток."):
            raise RuntimeError("Telegram did not confirm the MAGI-2 error message")
    else:
        raise seedance_standard_toapis.ToAPIsPending("MAGI-2 result is not ready for Telegram")
    await seedance_standard_toapis.delivery_complete(generation_id, mark=True)


async def worker_loop(control: GenQueueControl, activity: WorkerActivity, *, capacity=None) -> None:
    # Reserve capacity before removing a job from Redis. This bounds both
    # running jobs and tasks waiting to start, preventing unbounded prefetch.
    sem = capacity if capacity is not None else asyncio.Semaphore(MAX_CONCURRENCY)

    async def _run_one(job: Dict[str, Any]) -> None:
        try:
            await handle_job(job)
        except Exception as e:
            print("Job failed:", e)
        finally:
            activity.active_jobs -= 1
            sem.release()

    while True:
        await sem.acquire()
        try:
            activity.pause_id, job = await control.pop()
        except (RedisConnectionError, RedisTimeoutError) as exc:
            sem.release()
            print(f"Gen worker queue check failed: {type(exc).__name__}", flush=True)
            await asyncio.sleep(2)
            continue
        if not job:
            sem.release()
            await asyncio.sleep(1)
            continue
        activity.active_jobs += 1
        asyncio.create_task(_run_one(job))


def main() -> None:
    print(f"Gen worker started. queue={GEN_QUEUE_NAME} concurrency={MAX_CONCURRENCY}")
    with supabase_connection_fallback(
        SUPABASE_URL, os.getenv("GEN_SUPABASE_FALLBACK_URL", ""), worker="gen",
    ):
        asyncio.run(run_generation_worker())


if __name__ == "__main__":
    main()
