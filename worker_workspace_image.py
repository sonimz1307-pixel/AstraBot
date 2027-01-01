import asyncio
import video_moderation as moderation
from telegram_generation_repeat import result_keyboard
import base64
import json
import os
import time
from io import BytesIO
from media_files import MediaFiles
from typing import BinaryIO, Union
from uuid import uuid4
from typing import Any, Dict, List, Optional, Tuple

import httpx

from billing_db import add_tokens, resolve_billing_user_id, supabase as billing_supabase
from seedance25_billing import refund_seedance25_once
from gpt_image_26_kie import handle_gpt_image_26_kie, GPTImage26PreflightError
from nano_banana_3_kie import handle_nano_banana_3_kie
from nano_banana_3_billing import Charge as NB3Charge, refund_once as refund_nb3_once, verify_existing_charge as verify_nb3_charge
from nano_banana_3_usage import normalize_usage
from gpt_image_2_kie import handle_gpt_image_2_kie
from seedream_5_pro_kie import handle_seedream_5_pro_kie
from nano_banana_2_lite_kie import handle_nano_banana_2_lite
from kling_flow import upload_bytes_to_supabase
from queue_redis import dequeue_job, refresh_generation_lock, release_generation_lock
from app.services.legnext_midjourney import (
    LegnextMidjourneyError,
    create_midjourney_diffusion,
    create_midjourney_reroll,
    create_midjourney_variation,
    get_midjourney_job,
)
from app.services.workspace_worker_jobs import process_workspace_image_job, settle_image26_failure, settle_nb3_failure
from nano_pro_queue import consume_nano_pro
from nano_banana_3_queue import nb3_worker, NB3_QUEUE
from nano_banana_3_feature_flags import worker_enabled as nb3_worker_enabled
from gpt_image_26_queue import image26_worker, IMAGE26_QUEUE

WORKSPACE_IMAGE_QUEUE_NAME = (os.getenv("WORKSPACE_IMAGE_QUEUE_NAME", "workspace_image") or "workspace_image").strip() or "workspace_image"
WORKSPACE_IMAGE_CONCURRENCY = int(os.getenv("WORKSPACE_IMAGE_CONCURRENCY", "3") or "3")
image_sem = asyncio.Semaphore(WORKSPACE_IMAGE_CONCURRENCY)

WORKSPACE_GPT_IMAGE2_QUEUE_NAME = (os.getenv("WORKSPACE_GPT_IMAGE2_QUEUE_NAME", "workspace_gpt_image2") or "workspace_gpt_image2").strip() or "workspace_gpt_image2"
WORKSPACE_GPT_IMAGE2_CONCURRENCY = max(1, int(os.getenv("WORKSPACE_GPT_IMAGE2_CONCURRENCY", "5") or "5"))
gpt_image2_sem = asyncio.Semaphore(WORKSPACE_GPT_IMAGE2_CONCURRENCY)
GPT_IMAGE_2_LOCK_REFRESH_SEC = max(30.0, float(os.getenv("GPT_IMAGE_2_LOCK_REFRESH_SEC", "60") or "60"))
GPT_IMAGE_2_TOTAL_TIMEOUT_SEC = max(300.0, float(os.getenv("GPT_IMAGE_2_TOTAL_TIMEOUT_SEC", "1250") or "1250"))

WORKSPACE_NB2LITE_QUEUE_NAME = (os.getenv("WORKSPACE_NB2LITE_QUEUE_NAME", "workspace_nb2lite") or "workspace_nb2lite").strip() or "workspace_nb2lite"
WORKSPACE_NB2LITE_CONCURRENCY = int(os.getenv("WORKSPACE_NB2LITE_CONCURRENCY", "2") or "2")
nb2lite_sem = asyncio.Semaphore(WORKSPACE_NB2LITE_CONCURRENCY)

WORKSPACE_SEEDREAM5_QUEUE_NAME = (os.getenv("WORKSPACE_SEEDREAM5_QUEUE_NAME", "workspace_seedream5") or "workspace_seedream5").strip() or "workspace_seedream5"
WORKSPACE_SEEDREAM5_CONCURRENCY = int(os.getenv("WORKSPACE_SEEDREAM5_CONCURRENCY", "1") or "1")
seedream5_sem = asyncio.Semaphore(WORKSPACE_SEEDREAM5_CONCURRENCY)

MIDJOURNEY_TG_QUEUE_NAME = (os.getenv("MIDJOURNEY_TG_QUEUE_NAME", "telegram_midjourney") or "telegram_midjourney").strip() or "telegram_midjourney"
MIDJOURNEY_TG_CONCURRENCY = int(os.getenv("MIDJOURNEY_TG_CONCURRENCY", "1") or "1")
midjourney_tg_sem = asyncio.Semaphore(MIDJOURNEY_TG_CONCURRENCY)

TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TG_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}" if TELEGRAM_BOT_TOKEN else ""

MAIN_INTERNAL_URL = (os.getenv("MAIN_INTERNAL_URL") or "").strip().rstrip("/")
INTERNAL_API_KEY = (os.getenv("INTERNAL_API_KEY") or "").strip()
PROGRESS_STEP_SEC = float(os.getenv("GPT_IMAGE_2_PROGRESS_STEP_SEC", "4") or "4")
PROGRESS_SEQUENCE = (os.getenv("GPT_IMAGE_2_PROGRESS_SEQ") or "10,25,45,65,85,95").strip()
MIDJOURNEY_PROGRESS_STEP_SEC = float(os.getenv("MIDJOURNEY_TG_PROGRESS_STEP_SEC", "7") or "7")


def _parse_progress_seq() -> list[int]:
    values: list[int] = []
    for raw in PROGRESS_SEQUENCE.split(","):
        try:
            value = int(str(raw).strip())
        except Exception:
            continue
        if 0 <= value <= 99:
            values.append(value)
    return values or [10, 25, 45, 65, 85, 95]


async def tg_send_message(chat_id: int, text: str, reply_markup: Optional[dict] = None) -> Optional[int]:
    if not TG_API:
        print("[workspace_image] TELEGRAM_BOT_TOKEN is not set; cannot send message", flush=True)
        return None
    payload: Dict[str, Any] = {"chat_id": int(chat_id), "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    async with httpx.AsyncClient(timeout=25.0) as client:
        r = await client.post(f"{TG_API}/sendMessage", json=payload)
    try:
        data = r.json()
        if isinstance(data, dict) and data.get("ok"):
            return int(((data.get("result") or {}) if isinstance(data.get("result"), dict) else {}).get("message_id") or 0) or None
    except Exception:
        pass
    return None


async def tg_edit_message_text(chat_id: int, message_id: int, text: str) -> None:
    if not TG_API or not message_id:
        return
    async with httpx.AsyncClient(timeout=25.0) as client:
        r = await client.post(
            f"{TG_API}/editMessageText",
            json={"chat_id": int(chat_id), "message_id": int(message_id), "text": text},
        )
        if r.status_code == 400:
            return


async def _tg_post_multipart(method: str, *, data: dict, files: dict, timeout: float = 90.0) -> dict:
    if not TG_API:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(f"{TG_API}/{method}", data=data, files=files)
    try:
        payload = r.json()
    except Exception:
        payload = {}
    if r.status_code >= 400 or not (isinstance(payload, dict) and payload.get("ok")):
        detail = payload.get("description") if isinstance(payload, dict) else None
        detail = detail or (r.text[:400] if getattr(r, "text", None) else "") or f"Telegram {method} failed with HTTP {r.status_code}"
        raise RuntimeError(detail)
    return payload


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


def _upload_midjourney_tg_asset(*, user_id: int, payload: bytes, ext: str = "jpg", prefix: str = "result") -> str:
    if not payload:
        raise RuntimeError("empty Midjourney asset")
    safe_ext = str(ext or "jpg").strip().lower().lstrip(".") or "jpg"
    path = f"midjourney_tg/{int(user_id)}/{prefix}_{int(time.time())}_{uuid4().hex[:12]}.{safe_ext}"
    return str(upload_bytes_to_supabase(path, payload, _image_mime_type(safe_ext)) or "").strip()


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
    doc_bytes: Union[bytes, BinaryIO],
    *,
    filename: str = "file.jpg",
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
) -> Optional[int]:
    data: Dict[str, Any] = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"document": (filename, doc_bytes, "application/octet-stream")}
    payload = await _tg_post_multipart("sendDocument", data=data, files=files, timeout=120.0)
    return int(((payload.get("result") or {}) if isinstance(payload.get("result"), dict) else {}).get("message_id") or 0) or None


async def tg_send_photo_bytes(
    chat_id: int,
    photo_bytes: bytes,
    *,
    caption: Optional[str] = None,
    reply_markup: Optional[dict] = None,
    filename: Optional[str] = None,
    mime_type: Optional[str] = None,
) -> Optional[int]:
    ext = _detect_image_ext_from_bytes(photo_bytes, fallback="jpg")
    if ext == "jpeg":
        ext = "jpg"
    safe_filename = str(filename or f"result.{ext}").strip() or f"result.{ext}"
    safe_mime = str(mime_type or _image_mime_type(ext)).strip() or _image_mime_type(ext)

    if ext != "jpg" or len(photo_bytes or b"") > 9_500_000:
        return await tg_send_document_bytes(chat_id, photo_bytes, filename=safe_filename, caption=caption, reply_markup=_document_reply_markup(reply_markup))

    data: Dict[str, Any] = {"chat_id": str(chat_id)}
    if caption:
        data["caption"] = caption
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"photo": (safe_filename, photo_bytes, safe_mime)}
    try:
        payload = await _tg_post_multipart("sendPhoto", data=data, files=files, timeout=120.0)
        return int(((payload.get("result") or {}) if isinstance(payload.get("result"), dict) else {}).get("message_id") or 0) or None
    except Exception as exc:
        print(f"[workspace_image] sendPhoto failed, fallback to document: {exc}", flush=True)
        return await tg_send_document_bytes(chat_id, photo_bytes, filename=safe_filename, caption=caption, reply_markup=_document_reply_markup(reply_markup))


async def register_dl2k_slot(chat_id: int, user_id: int, image_bytes: bytes) -> Optional[str]:
    if not MAIN_INTERNAL_URL or not image_bytes:
        return None
    headers: Dict[str, str] = {}
    if INTERNAL_API_KEY:
        headers["x-internal-key"] = INTERNAL_API_KEY
    payload = {
        "chat_id": int(chat_id),
        "user_id": int(user_id),
        "bytes_b64": base64.b64encode(image_bytes).decode("ascii"),
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(f"{MAIN_INTERNAL_URL}/internal/dl2k", json=payload, headers=headers)
        if r.status_code != 200:
            return None
        data = r.json()
        if isinstance(data, dict) and data.get("ok") and data.get("token"):
            return str(data["token"])
    except Exception as exc:
        print(f"[workspace_image] register_dl2k_slot failed: {exc}", flush=True)
    return None


def _download_keyboard(token: Optional[str], resolution: str) -> Optional[dict]:
    if not token:
        return None
    res = str(resolution or "").strip().upper()
    if res == "4K":
        label = "⬇️ Скачать оригинал 4К"
    elif res == "1K":
        label = "⬇️ Скачать оригинал 1К"
    else:
        label = "⬇️ Скачать оригинал 2К"
    return {"inline_keyboard": [[{"text": label, "callback_data": f"dl2k:{token}"}]]}


async def _download_bytes(url: str, *, timeout: float = 180.0) -> bytes:
    safe_url = str(url or "").strip()
    if not safe_url:
        raise RuntimeError("empty download url")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        r = await client.get(safe_url)
        r.raise_for_status()
        return r.content


def _safe_public_provider_url(raw: Any) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    if not (value.startswith("http://") or value.startswith("https://")):
        return ""
    # Never pass Telegram bot-file URLs to external providers: they contain TELEGRAM_BOT_TOKEN.
    if "/file/bot" in value:
        return ""
    return value


async def _telegram_file_path(file_id: str) -> str:
    clean_file_id = str(file_id or "").strip()
    if not clean_file_id:
        raise RuntimeError("empty Telegram file_id")
    if not TG_API or not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.get(f"{TG_API}/getFile", params={"file_id": clean_file_id})
    try:
        payload = r.json()
    except Exception:
        payload = {}
    if r.status_code >= 400 or not (isinstance(payload, dict) and payload.get("ok")):
        detail = payload.get("description") if isinstance(payload, dict) else None
        detail = detail or (r.text[:300] if getattr(r, "text", None) else "") or f"HTTP {r.status_code}"
        raise RuntimeError(f"Telegram getFile failed: {detail}")
    file_path = str(((payload.get("result") or {}) if isinstance(payload, dict) else {}).get("file_path") or "").strip()
    if not file_path:
        raise RuntimeError("Telegram getFile returned empty file_path")
    return file_path


async def _download_telegram_file_bytes(file_id: str) -> bytes:
    file_path = await _telegram_file_path(file_id)
    # This tokenized URL is used only internally for download, never sent to KIE.
    url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
    return await _download_bytes(url, timeout=180.0)


def _upload_nano_banana_2_lite_tg_ref(*, user_id: int, payload: bytes, idx: int) -> str:
    if not payload:
        raise RuntimeError("empty Nano Banana 2 Lite reference image")
    ext = _detect_image_ext_from_bytes(payload, fallback="jpg")
    if ext == "jpeg":
        ext = "jpg"
    path = f"workspace_refs/{int(user_id)}/nano_banana_2_lite/{int(time.time())}_{uuid4().hex[:12]}_ref_{idx}.{ext}"
    return str(upload_bytes_to_supabase(path, payload, _image_mime_type(ext)) or "").strip()


async def _prepare_nano_banana_2_lite_reference_urls(
    *,
    user_id: int,
    photo_urls: List[str],
    photo_file_ids: List[str],
    max_refs: int = 10,
) -> List[str]:
    urls: List[str] = []
    seen = set()

    def _add_url(raw: Any) -> None:
        value = _safe_public_provider_url(raw)
        if not value or value in seen or len(urls) >= max_refs:
            return
        seen.add(value)
        urls.append(value)

    for raw in photo_urls or []:
        _add_url(raw)

    for idx, file_id in enumerate(photo_file_ids or [], start=1):
        if len(urls) >= max_refs:
            break
        clean_file_id = str(file_id or "").strip()
        if not clean_file_id:
            continue
        payload = await _download_telegram_file_bytes(clean_file_id)
        _add_url(_upload_nano_banana_2_lite_tg_ref(user_id=user_id, payload=payload, idx=idx))
        del payload

    return urls[:max_refs]


async def _wait_for_midjourney_job(job_id: str, *, poll_interval_sec: float = 3.0, timeout_sec: float = 900.0) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()
    started = loop.time()
    while True:
        payload = await get_midjourney_job(job_id)
        status = str(payload.get("status") or "").strip().lower()
        if status in {"completed", "failed"}:
            return payload
        if (loop.time() - started) >= timeout_sec:
            raise LegnextMidjourneyError(f"Midjourney polling timeout for job {job_id}")
        await asyncio.sleep(poll_interval_sec)


def _make_midjourney_grid(image_items: List[Tuple[Union[bytes, BinaryIO], str]]) -> bytes:
    """Create a 2x2 preview grid for the Telegram gallery."""
    from PIL import Image, ImageDraw  # type: ignore

    if not image_items:
        raise RuntimeError("no images for grid")

    cell = 768
    gap = 10
    bg = (18, 18, 18)
    grid = Image.new("RGB", (cell * 2 + gap, cell * 2 + gap), bg)
    positions = [(0, 0), (cell + gap, 0), (0, cell + gap), (cell + gap, cell + gap)]

    for idx, (payload, _ext) in enumerate(image_items[:4], start=1):
        ox, oy = positions[idx - 1]
        with Image.open(BytesIO(payload) if isinstance(payload, bytes) else payload) as source:
            with source.convert("RGB") as img:
                img.thumbnail((cell, cell), Image.LANCZOS)
                x = ox + (cell - img.width) // 2
                y = oy + (cell - img.height) // 2
                grid.paste(img, (x, y))
        draw = ImageDraw.Draw(grid)
        draw.rounded_rectangle((ox + 16, oy + 16, ox + 92, oy + 62), radius=12, fill=(0, 0, 0))
        draw.text((ox + 30, oy + 27), f"#{idx}", fill=(255, 255, 255))

    out = BytesIO()
    try:
        grid.save(out, format="JPEG", quality=92, optimize=True)
        return out.getvalue()
    finally:
        grid.close()


def _midjourney_grid_keyboard(session_token: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "1️⃣ Открыть #1", "callback_data": f"mjr:{session_token}:open:0"},
                {"text": "2️⃣ Открыть #2", "callback_data": f"mjr:{session_token}:open:1"},
            ],
            [
                {"text": "3️⃣ Открыть #3", "callback_data": f"mjr:{session_token}:open:2"},
                {"text": "4️⃣ Открыть #4", "callback_data": f"mjr:{session_token}:open:3"},
            ],
            [
                {"text": "🔄 Reroll все 4", "callback_data": f"mjr:{session_token}:reroll"},
                {"text": "📄 Prompt", "callback_data": f"mjr:{session_token}:prompt"},
            ],
            [{"text": "⬇️ Скачать все", "callback_data": f"mjr:{session_token}:download_all"}],
            [{"text": "🆕 Новый prompt", "callback_data": f"mjr:{session_token}:new"}],
        ]
    }


async def register_midjourney_session(payload: Dict[str, Any]) -> Optional[str]:
    if not MAIN_INTERNAL_URL:
        return None
    headers: Dict[str, str] = {}
    if INTERNAL_API_KEY:
        headers["x-internal-key"] = INTERNAL_API_KEY
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(f"{MAIN_INTERNAL_URL}/internal/midjourney/register", json=payload, headers=headers)
        if r.status_code != 200:
            print(f"[workspace_image] Midjourney register failed HTTP {r.status_code}: {r.text[:300]}", flush=True)
            return None
        data = r.json()
        if isinstance(data, dict) and data.get("ok") and data.get("token"):
            return str(data["token"])
    except Exception as exc:
        print(f"[workspace_image] register_midjourney_session failed: {exc}", flush=True)
    return None


async def process_telegram_midjourney_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    action = str(job.get("mj_action") or "generate").strip().lower() or "generate"
    run_prompt = str(job.get("run_prompt") or "").strip()
    source_task_id = str(job.get("source_task_id") or "").strip()
    selected_image_no = int(job.get("selected_image_no") or 0)
    variation_type_name = str(job.get("variation_type") or "subtle").strip().lower()
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip() or None
    refund_reason = str(job.get("refund_reason") or "midjourney_refund").strip() or "midjourney_refund"
    model = str(job.get("model") or "midjourney-v7").strip() or "midjourney-v7"
    aspect_ratio = str(job.get("aspect_ratio") or "1:1").strip() or "1:1"
    speed_mode = str(job.get("speed_mode") or "fast").strip() or "fast"
    prompt = str(job.get("prompt") or "").strip()
    settings = job.get("settings") if isinstance(job.get("settings"), dict) else {}

    status_msg_id = await tg_send_message(
        chat_id,
        f"⏳ Midjourney: задача в обработке…\nМодель: {model.replace('midjourney-', 'Midjourney ').replace('v', 'V')}\nФормат: {aspect_ratio}\nСкорость: {speed_mode.title()}",
    )
    stop = asyncio.Event()

    async def _progress_loop() -> None:
        if not status_msg_id:
            return
        seq = [10, 20, 35, 50, 65, 80, 90, 95]
        i = 0
        while not stop.is_set():
            pct = seq[min(i, len(seq) - 1)]
            i += 1
            try:
                await tg_edit_message_text(chat_id, status_msg_id, f"⏳ Midjourney: обработка… {pct}%\nФормат: {aspect_ratio}\nСкорость: {speed_mode.title()}")
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=MIDJOURNEY_PROGRESS_STEP_SEC)
            except asyncio.TimeoutError:
                continue

    originals = MediaFiles(follow_redirects=True)
    progress_task = asyncio.create_task(_progress_loop())

    try:
        if action == "generate":
            if not run_prompt:
                raise LegnextMidjourneyError("Midjourney prompt is empty")
            created = await create_midjourney_diffusion(text=run_prompt)
        elif action == "reroll":
            if not source_task_id:
                raise LegnextMidjourneyError("Midjourney reroll requires source_task_id")
            created = await create_midjourney_reroll(job_id=source_task_id)
        elif action == "variation":
            if not source_task_id:
                raise LegnextMidjourneyError("Midjourney variation requires source_task_id")
            if selected_image_no < 0 or selected_image_no > 3:
                raise LegnextMidjourneyError("Midjourney variation requires image_no 0..3")
            variation_type = 1 if variation_type_name == "strong" else 0
            created = await create_midjourney_variation(
                job_id=source_task_id,
                image_no=int(selected_image_no),
                variation_type=variation_type,
            )
        else:
            raise LegnextMidjourneyError(f"Unsupported Midjourney action: {action}")

        provider_task_id = str(created.get("job_id") or "").strip()
        if not provider_task_id:
            raise LegnextMidjourneyError("Midjourney API did not return job_id")

        final_payload = await _wait_for_midjourney_job(provider_task_id)
        status = str(final_payload.get("status") or "").strip().lower()
        if status != "completed":
            error = final_payload.get("error") or {}
            message = str(error.get("message") or error.get("raw_message") or final_payload.get("detail") or f"Midjourney task finished with status {status}")
            raise LegnextMidjourneyError(message)

        output = final_payload.get("output") or {}
        image_urls = [str(item or "").strip() for item in (output.get("image_urls") or []) if str(item or "").strip()]
        single_image_url = str(output.get("image_url") or "").strip()
        if not image_urls and single_image_url:
            image_urls = [single_image_url]
        if not image_urls:
            raise LegnextMidjourneyError("Midjourney completed without image URLs")

        image_items: List[Tuple[Union[bytes, BinaryIO], str]] = []
        image_entries: List[Dict[str, str]] = []
        for url in image_urls[:4]:
            original = await originals.get(url)
            payload = original.read()
            await moderation.review_bytes(payload, video=False)
            ext = _detect_image_ext_from_bytes(payload, fallback="jpg")
            image_items.append((original, ext))
        for idx, ((original, ext), url) in enumerate(zip(image_items, image_urls), start=1):
            original.seek(0)
            payload = original.read()
            try:
                stored_url = _upload_midjourney_tg_asset(user_id=user_id, payload=payload, ext=ext, prefix=f"image_{idx}")
            except Exception as upload_exc:
                print(f"[workspace_image] Midjourney original upload failed idx={idx}: {upload_exc}", flush=True)
                stored_url = str(url or "").strip()
            image_entries.append({"url": stored_url, "ext": ext})
            del payload

        if not image_items:
            raise LegnextMidjourneyError("Midjourney images could not be downloaded")

        grid_bytes = _make_midjourney_grid(image_items)
        try:
            grid_url = _upload_midjourney_tg_asset(user_id=user_id, payload=grid_bytes, ext="jpg", prefix="grid")
        except Exception as upload_exc:
            print(f"[workspace_image] Midjourney grid upload failed: {upload_exc}", flush=True)
            grid_url = ""

        session_payload = {
            "chat_id": int(chat_id),
            "user_id": int(user_id),
            "provider_task_id": provider_task_id,
            "source_task_id": source_task_id,
            "prompt": prompt,
            "run_prompt": run_prompt,
            "model": model,
            "action": action,
            "selected_image_no": selected_image_no,
            "variation_type": variation_type_name,
            "settings": settings,
            "aspect_ratio": aspect_ratio,
            "speed_mode": speed_mode,
            "charge_tokens": charge_tokens,
            "images": image_entries,
            "grid_url": grid_url,
        }
        session_token = await register_midjourney_session(session_payload)
        if session_token:
            image_items.clear()
            originals.close()

        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Midjourney: готово. Отправляю галерею…")
            except Exception:
                pass

        model_title = "Midjourney V8.1" if model == "midjourney-v8.1" else "Midjourney V7"
        action_title = "Готово: 4 варианта"
        if action == "reroll":
            action_title = "Reroll готов: новая подборка из 4 вариантов"
        elif action == "variation":
            action_title = f"Remix готов: 4 варианта по изображению #{int(selected_image_no) + 1}"

        caption = (
            f"{model_title}\n\n"
            f"{action_title}\n"
            f"Формат: {aspect_ratio}\n"
            f"Скорость: {speed_mode.title()}\n"
            "Выбери изображение для просмотра или remix."
        )
        keyboard = await result_keyboard(job, "midjourney", (
            "prompt", "run_prompt", "model", "aspect_ratio", "speed_mode", "settings",
            "mj_action", "source_task_id", "selected_image_no", "variation_type",
        ), keyboard=_midjourney_grid_keyboard(session_token) if session_token else None)
        if session_token:
            await tg_send_photo_bytes(
                chat_id,
                grid_bytes,
                caption=caption,
                reply_markup=keyboard,
                filename="midjourney_grid.jpg",
                mime_type="image/jpeg",
            )
        else:
            await tg_send_photo_bytes(
                chat_id,
                grid_bytes,
                caption=caption + "\n\n⚠️ Не удалось зарегистрировать галерею. Отправляю 4 оригинала файлами.",
                reply_markup=keyboard,
                filename="midjourney_grid.jpg",
                mime_type="image/jpeg",
            )
            for idx, (payload, ext) in enumerate(image_items[:4], start=1):
                try:
                    payload.seek(0)
                    await tg_send_document_bytes(chat_id, payload, filename=f"midjourney_{idx}.{ext or 'jpg'}", caption=f"⬇️ Midjourney оригинал #{idx}")
                except Exception as send_exc:
                    print(f"[workspace_image] Midjourney fallback original send failed idx={idx}: {send_exc}", flush=True)
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Midjourney: готово")
            except Exception:
                pass
        return

    except Exception as exc:
        err = str(exc)[:800]
        print(f"[workspace_image] Midjourney job failed job={job.get('job_id')}: {err}", flush=True)
        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        refund_status = ""
        if charge_tokens and charge_ref_id and user_id:
            try:
                add_tokens(user_id, int(charge_tokens), reason=refund_reason, ref_id=charge_ref_id, meta={"stage": "worker_failed", "provider": "midjourney", "action": action, "error": err})
                refund_status = "Токены возвращены."
            except Exception as refund_exc:
                print(f"[workspace_image] Midjourney refund failed: {refund_exc}", flush=True)
                refund_status = "Автовозврат токенов не удалось подтвердить. Если баланс не восстановится автоматически, напиши в поддержку."
        text = f"❌ Midjourney: ошибка генерации." + (f"\n{refund_status}" if refund_status else "") + f"\n{err}"
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, text)
                return
            except Exception:
                pass
        await tg_send_message(chat_id, text)
    finally:
        originals.close()


async def process_telegram_nano_banana_2_lite_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    prompt = str(job.get("prompt") or "").strip()
    aspect_ratio = str(job.get("aspect_ratio") or "auto").strip() or "auto"
    photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
    photo_urls = [str(item or "").strip() for item in (job.get("photo_urls") or []) if str(item or "").strip()]
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip() or None
    refund_reason = str(job.get("refund_reason") or "nano_banana_2_lite_refund").strip() or "nano_banana_2_lite_refund"

    status_msg_id = await tg_send_message(chat_id, f"⏳ Nano Banana 2 Lite: задача в обработке…\nКачество: 1K\nФормат: {aspect_ratio}")
    stop = asyncio.Event()

    async def _progress_loop() -> None:
        if not status_msg_id:
            return
        seq = _parse_progress_seq()
        i = 0
        while not stop.is_set():
            pct = seq[min(i, len(seq) - 1)]
            i += 1
            try:
                await tg_edit_message_text(chat_id, status_msg_id, f"⏳ Nano Banana 2 Lite: обработка… {pct}%\nКачество: 1K\nФормат: {aspect_ratio}")
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
            except asyncio.TimeoutError:
                continue

    progress_task = asyncio.create_task(_progress_loop())

    try:
        ref_urls = await _prepare_nano_banana_2_lite_reference_urls(
            user_id=user_id,
            photo_urls=photo_urls[:10],
            photo_file_ids=photo_file_ids[:10],
            max_refs=10,
        )
        out_bytes, ext = await handle_nano_banana_2_lite(
            prompt,
            source_image_urls=ref_urls,
            aspect_ratio=aspect_ratio,
            require_source_image=bool(photo_urls or photo_file_ids),
        )
        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Nano Banana 2 Lite: готово. Отправляю файл…")
            except Exception:
                pass

        await moderation.review_bytes(out_bytes, video=False)

        token = await register_dl2k_slot(chat_id, user_id, out_bytes)
        reply_markup = _download_keyboard(token, "1K")
        await tg_send_photo_bytes(
            chat_id,
            out_bytes,
            caption="✅ Готово (Nano Banana 2 Lite • 1K)",
            reply_markup=await result_keyboard(job, "nano_banana_2_lite", (
                "prompt", "aspect_ratio", "photo_file_id", "photo_file_ids",
            ), keyboard=reply_markup),
            filename=f"nano_banana_2_lite.{ext or 'jpg'}",
            mime_type=_image_mime_type(ext or "jpg"),
        )
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Nano Banana 2 Lite: готово")
            except Exception:
                pass
        return
    except Exception as exc:
        err = str(exc)[:800]
        print(f"[workspace_image] Nano Banana 2 Lite job failed job={job.get('job_id')}: {err}", flush=True)
        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        refund_status = ""
        if charge_tokens and charge_ref_id and user_id:
            try:
                add_tokens(user_id, int(charge_tokens), reason=refund_reason, ref_id=charge_ref_id, meta={"stage": "worker_failed", "provider": "nano_banana_2_lite", "error": err})
                refund_status = "Токены возвращены."
            except Exception as refund_exc:
                print(f"[workspace_image] Nano Banana 2 Lite refund failed: {refund_exc}", flush=True)
                refund_status = "Автовозврат токенов не удалось подтвердить. Если баланс не восстановится автоматически, напиши в поддержку."
        text = f"❌ Nano Banana 2 Lite: ошибка генерации." + (f"\n{refund_status}" if refund_status else "") + f"\n{err}"
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, text)
                return
            except Exception:
                pass
        await tg_send_message(chat_id, text)


async def process_telegram_seedream_5_pro_kie_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    prompt = str(job.get("prompt") or "").strip()
    mode = str(job.get("mode") or "text_to_image").strip().lower()
    resolution = str(job.get("resolution") or "2K").strip().upper() or "2K"
    aspect_ratio = str(job.get("aspect_ratio") or "16:9").strip() or "16:9"
    photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
    photo_urls = [str(item or "").strip() for item in (job.get("photo_urls") or []) if str(item or "").strip()]
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip() or None
    refund_reason = str(job.get("refund_reason") or "seedream_5_pro_refund").strip() or "seedream_5_pro_refund"

    status_msg_id = await tg_send_message(chat_id, f"⏳ Seedream 5.0 Pro: задача в обработке…\nКачество: {resolution}\nФормат: {aspect_ratio}")
    stop = asyncio.Event()

    async def _progress_loop() -> None:
        if not status_msg_id:
            return
        seq = _parse_progress_seq()
        i = 0
        while not stop.is_set():
            pct = seq[min(i, len(seq) - 1)]
            i += 1
            try:
                await tg_edit_message_text(chat_id, status_msg_id, f"⏳ Seedream 5.0 Pro: обработка… {pct}%\nКачество: {resolution}\nФормат: {aspect_ratio}")
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=PROGRESS_STEP_SEC)
            except asyncio.TimeoutError:
                continue

    progress_task = asyncio.create_task(_progress_loop())

    try:
        out_bytes, ext = await handle_seedream_5_pro_kie(
            prompt,
            mode=mode,
            source_image_urls=photo_urls[:10],
            telegram_file_ids=photo_file_ids[:10],
            resolution=resolution,
            aspect_ratio=aspect_ratio,
        )
        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Seedream 5.0 Pro: готово. Отправляю файл…")
            except Exception:
                pass

        await moderation.review_bytes(out_bytes, video=False)

        token = await register_dl2k_slot(chat_id, user_id, out_bytes)
        reply_markup = _download_keyboard(token, resolution)
        await tg_send_photo_bytes(
            chat_id,
            out_bytes,
            caption=f"✅ Готово (Seedream 5.0 Pro • {resolution})",
            reply_markup=await result_keyboard(job, "seedream_5_pro", (
                "prompt", "mode", "resolution", "aspect_ratio", "photo_file_ids", "photo_urls",
            ), keyboard=reply_markup),
            filename=f"seedream_5_pro.{ext or 'jpg'}",
            mime_type=_image_mime_type(ext or "jpg"),
        )
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Seedream 5.0 Pro: готово")
            except Exception:
                pass
        return
    except Exception as exc:
        err = str(exc)[:800]
        print(f"[workspace_image] Seedream 5.0 Pro job failed job={job.get('job_id')}: {err}", flush=True)
        stop.set()
        try:
            await progress_task
        except Exception:
            pass
        refund_status = ""
        if charge_tokens and charge_ref_id and user_id:
            try:
                add_tokens(user_id, int(charge_tokens), reason=refund_reason, ref_id=charge_ref_id, meta={"stage": "worker_failed", "provider": "seedream_5_pro", "error": err})
                refund_status = "Токены возвращены."
            except Exception as refund_exc:
                print(f"[workspace_image] Seedream 5.0 Pro refund failed: {refund_exc}", flush=True)
                refund_status = "Автовозврат токенов не удалось подтвердить. Если баланс не восстановится автоматически, напиши в поддержку."
        text = f"❌ Seedream 5.0 Pro: ошибка генерации." + (f"\n{refund_status}" if refund_status else "") + f"\n{err}"
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, text)
                return
            except Exception:
                pass
        await tg_send_message(chat_id, text)


async def process_telegram_gpt_image_2_kie_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    prompt = str(job.get("prompt") or "").strip()
    mode = str(job.get("mode") or "text_to_image").strip().lower()
    resolution = str(job.get("resolution") or "2K").strip().upper() or "2K"
    aspect_ratio = str(job.get("aspect_ratio") or "auto").strip() or "auto"
    photo_file_ids = [str(item or "").strip() for item in (job.get("photo_file_ids") or []) if str(item or "").strip()]
    photo_urls = [str(item or "").strip() for item in (job.get("photo_urls") or []) if str(item or "").strip()]
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip() or None
    refund_reason = str(job.get("refund_reason") or "gpt_image_2_refund").strip() or "gpt_image_2_refund"
    lock_name = str(job.get("generation_lock_name") or "gpt_image_2").strip() or "gpt_image_2"
    lock_owner = str(job.get("generation_lock_owner") or job.get("job_id") or "").strip()
    lock_ttl_sec = max(900, int(job.get("generation_lock_ttl_sec") or 14_400))

    status_msg_id: Optional[int] = None
    progress_stop = asyncio.Event()
    progress_task: Optional[asyncio.Task] = None
    lock_stop = asyncio.Event()
    lock_task: Optional[asyncio.Task] = None

    async def _lock_heartbeat() -> None:
        if not user_id or not lock_owner:
            return
        while not lock_stop.is_set():
            try:
                await asyncio.wait_for(lock_stop.wait(), timeout=GPT_IMAGE_2_LOCK_REFRESH_SEC)
                break
            except asyncio.TimeoutError:
                pass
            try:
                refreshed = await refresh_generation_lock(
                    user_id,
                    lock_owner,
                    lock_name=lock_name,
                    ttl_sec=lock_ttl_sec,
                )
                if not refreshed:
                    print(
                        f"[workspace_image] GPT Image 2 lock is no longer owned "
                        f"user={user_id} job={job.get('job_id')}",
                        flush=True,
                    )
            except Exception as exc:
                # A temporary Redis problem must not cancel a provider task.
                print(
                    f"[workspace_image] GPT Image 2 lock heartbeat failed "
                    f"user={user_id} job={job.get('job_id')}: {exc}",
                    flush=True,
                )

    async def _progress_loop() -> None:
        if not status_msg_id:
            return
        seq = _parse_progress_seq()
        i = 0
        while not progress_stop.is_set():
            pct = seq[min(i, len(seq) - 1)]
            i += 1
            try:
                await tg_edit_message_text(
                    chat_id,
                    status_msg_id,
                    f"⏳ Gpt Image 2: обработка… {pct}%\nКачество: {resolution}\nФормат: {aspect_ratio}",
                )
            except Exception:
                pass
            try:
                await asyncio.wait_for(progress_stop.wait(), timeout=PROGRESS_STEP_SEC)
            except asyncio.TimeoutError:
                continue

    if user_id and lock_owner:
        lock_task = asyncio.create_task(_lock_heartbeat())

    try:
        status_msg_id = await tg_send_message(
            chat_id,
            f"⏳ Gpt Image 2: задача в обработке…\nКачество: {resolution}\nФормат: {aspect_ratio}",
        )
        progress_task = asyncio.create_task(_progress_loop())

        out_bytes, ext = await asyncio.wait_for(
            handle_gpt_image_2_kie(
                prompt,
                mode=mode,
                source_image_urls=photo_urls[:16],
                telegram_file_ids=photo_file_ids[:16],
                resolution=resolution,
                aspect_ratio=aspect_ratio,
            ),
            timeout=GPT_IMAGE_2_TOTAL_TIMEOUT_SEC,
        )

        progress_stop.set()
        if progress_task:
            try:
                await progress_task
            except Exception:
                pass
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Gpt Image 2: готово. Отправляю файл…")
            except Exception:
                pass

        await moderation.review_bytes(out_bytes, video=False)

        token = await register_dl2k_slot(chat_id, user_id, out_bytes)
        reply_markup = _download_keyboard(token, resolution)
        await tg_send_photo_bytes(
            chat_id,
            out_bytes,
            caption=f"✅ Готово (Gpt Image 2 • {resolution})",
            reply_markup=await result_keyboard(job, "gpt_image_2_kie", (
                "prompt", "mode", "resolution", "aspect_ratio", "photo_file_ids", "photo_urls",
            ), keyboard=reply_markup),
            filename=f"gpt_image_2.{ext or 'jpg'}",
            mime_type=_image_mime_type(ext or "jpg"),
        )
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, "✅ Gpt Image 2: готово")
            except Exception:
                pass
    except Exception as exc:
        if isinstance(exc, asyncio.TimeoutError):
            err = f"Превышено максимальное время ожидания ({int(GPT_IMAGE_2_TOTAL_TIMEOUT_SEC)} сек.)"
        else:
            err = str(exc)[:800]
        print(f"[workspace_image] Gpt Image 2 job failed job={job.get('job_id')}: {err}", flush=True)
        progress_stop.set()
        if progress_task:
            try:
                await progress_task
            except Exception:
                pass
        refund_status = ""
        if charge_tokens and charge_ref_id and user_id:
            try:
                add_tokens(
                    user_id,
                    int(charge_tokens),
                    reason=refund_reason,
                    ref_id=charge_ref_id,
                    meta={"stage": "worker_failed", "provider": "gpt_image_2_kie", "error": err},
                )
                refund_status = "Токены возвращены."
            except Exception as refund_exc:
                print(f"[workspace_image] Gpt Image 2 refund failed: {refund_exc}", flush=True)
                refund_status = "Автовозврат токенов не удалось подтвердить. Если баланс не восстановится автоматически, напиши в поддержку."
        text = f"❌ Gpt Image 2: ошибка генерации." + (f"\n{refund_status}" if refund_status else "") + f"\n{err}"
        if status_msg_id:
            try:
                await tg_edit_message_text(chat_id, status_msg_id, text)
            except Exception:
                await tg_send_message(chat_id, text)
        else:
            await tg_send_message(chat_id, text)
    finally:
        progress_stop.set()
        if progress_task and not progress_task.done():
            progress_task.cancel()
            try:
                await progress_task
            except BaseException:
                pass

        lock_stop.set()
        if lock_task:
            try:
                await lock_task
            except BaseException:
                pass
        if user_id and lock_owner:
            try:
                released = await release_generation_lock(user_id, lock_owner, lock_name=lock_name)
                print(
                    f"[workspace_image] GPT Image 2 lock release "
                    f"user={user_id} job={job.get('job_id')} released={released}",
                    flush=True,
                )
            except Exception as exc:
                print(
                    f"[workspace_image] GPT Image 2 lock release failed "
                    f"user={user_id} job={job.get('job_id')}: {exc}",
                    flush=True,
                )


async def _process_workspace_image_queue_job(job: Dict[str, Any]) -> None:
    kind = str(job.get("kind") or "").strip().lower()
    if kind == "workspace_image_run":
        await process_workspace_image_job(job)
        print(f"[workspace_image] completed workspace image job={job.get('job_id')}", flush=True)
        return
    if kind == "telegram_nano_banana_2_lite_run":
        await process_telegram_nano_banana_2_lite_job(job)
        print(f"[workspace_image] completed telegram Nano Banana 2 Lite job={job.get('job_id')}", flush=True)
        return
    if kind == "telegram_gpt_image_2_kie_run":
        await process_telegram_gpt_image_2_kie_job(job)
        print(f"[workspace_image] completed telegram Gpt Image 2 job={job.get('job_id')}", flush=True)
        return
    if kind == "telegram_seedream_5_pro_kie_run":
        await process_telegram_seedream_5_pro_kie_job(job)
        print(f"[workspace_image] completed telegram Seedream 5.0 Pro job={job.get('job_id')}", flush=True)
        return
    print(f"[workspace_image] skipped unsupported workspace-image kind={kind} job={job.get('job_id')}", flush=True)


async def _process_midjourney_tg_queue_job(job: Dict[str, Any]) -> None:
    kind = str(job.get("kind") or "").strip().lower()
    if kind == "telegram_midjourney_run":
        await process_telegram_midjourney_job(job)
        print(f"[workspace_image] completed telegram Midjourney job={job.get('job_id')}", flush=True)
        return
    print(f"[workspace_image] skipped unsupported Midjourney kind={kind} job={job.get('job_id')}", flush=True)


async def _run_acquired_job(
    *,
    job: Dict[str, Any],
    sem: asyncio.Semaphore,
    processor,
    queue_label: str,
) -> None:
    try:
        await processor(job)
    except Exception as exc:
        print(f"[workspace_image] unhandled job error queue={queue_label} job={job.get('job_id')}: {exc}", flush=True)
    finally:
        sem.release()


async def _consume_queue(
    *,
    queue_name: str,
    sem: asyncio.Semaphore,
    processor,
    queue_label: str,
) -> None:
    tasks: set[asyncio.Task] = set()
    while True:
        await sem.acquire()
        try:
            job: Optional[Dict[str, Any]] = await dequeue_job(timeout_sec=10, queue_names=[queue_name])
        except Exception as exc:
            sem.release()
            print(f"[workspace_image] dequeue crashed queue={queue_label}: {exc}", flush=True)
            await asyncio.sleep(2)
            continue

        if not job:
            sem.release()
            done = {t for t in tasks if t.done()}
            for task in done:
                try:
                    task.result()
                except Exception as exc:
                    print(f"[workspace_image] task finished with error queue={queue_label}: {exc}", flush=True)
            tasks -= done
            continue

        task = asyncio.create_task(
            _run_acquired_job(job=job, sem=sem, processor=processor, queue_label=queue_label)
        )
        tasks.add(task)
        done = {t for t in tasks if t.done()}
        for done_task in done:
            try:
                done_task.result()
            except Exception as exc:
                print(f"[workspace_image] task finished with error queue={queue_label}: {exc}", flush=True)
        tasks -= done




def _telegram_image26_charge_row(job: Dict[str, Any]):
    raw_user_id = int(job.get("user_id") or 0)
    billing_user_id = int(resolve_billing_user_id(raw_user_id) or 0) if raw_user_id else 0
    ref_id = str(job.get("charge_ref_id") or "").strip()
    reason = str(job.get("charge_reason") or "").strip()
    amount = int(job.get("charge_tokens") or 0)
    if not billing_supabase or not billing_user_id or not ref_id or not reason or amount <= 0:
        raise RuntimeError("GPT Image 2.6 Telegram charge metadata is incomplete")
    rows = billing_supabase.table("bot_balance_ledger").select(
        "delta_tokens,meta"
    ).eq("telegram_user_id", billing_user_id).eq("reason", reason).eq(
        "ref_id", ref_id
    ).limit(2).execute().data
    if not isinstance(rows, list) or len(rows) > 1:
        raise RuntimeError("GPT Image 2.6 Telegram charge is ambiguous")
    if not rows:
        return billing_user_id, None
    row = rows[0]
    meta = row.get("meta") if isinstance(row, dict) else None
    if (
        not isinstance(meta, dict)
        or int(row.get("delta_tokens") or 0) != -amount
        or meta.get("provider") != "gpt_image_26"
        or meta.get("model") != str(job.get("model") or "")
    ):
        raise RuntimeError("GPT Image 2.6 Telegram debit does not match the queued job")
    return billing_user_id, row


async def settle_telegram_image26_failure(job: Dict[str, Any]) -> None:
    billing_user_id, debit = await asyncio.to_thread(_telegram_image26_charge_row, job)
    chat_id = int(job.get("chat_id") or 0)
    if debit is None:
        if chat_id:
            await tg_send_message(chat_id, "❌ GPT Image 2.6: списание не подтверждено, генерация не запускалась. Токены не списаны.")
        return
    amount = int(job.get("charge_tokens") or 0)
    ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "").strip()
    if not refund_reason:
        raise RuntimeError("GPT Image 2.6 refund reason is missing")
    await asyncio.to_thread(
        refund_seedance25_once,
        billing_user_id,
        amount,
        reason=refund_reason,
        ref_id=ref_id,
        meta={"provider": "gpt_image_26", "model": str(job.get("model") or ""),
              "surface": "telegram", "stage": "confirmed_provider_failure"},
    )
    rows = await asyncio.to_thread(
        lambda: billing_supabase.table("bot_balance_ledger").select(
            "delta_tokens"
        ).eq("telegram_user_id", billing_user_id).eq("reason", refund_reason).eq(
            "ref_id", ref_id
        ).limit(2).execute().data
    )
    if not isinstance(rows, list) or len(rows) != 1 or int(rows[0].get("delta_tokens") or 0) != amount:
        raise RuntimeError("GPT Image 2.6 Telegram refund is not confirmed")
    if chat_id:
        await tg_send_message(chat_id, f"✅ GPT Image 2.6: подтверждённая ошибка провайдера. Возвращено {amount} токен(а).")


async def process_telegram_gpt_image_26_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id=None,
    before_provider_submit=None,
) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    prompt = str(job.get("prompt") or "").strip()
    mode = str(job.get("mode") or "text_to_image").strip().lower()
    model = str(job.get("model") or "").strip().lower()
    aspect_ratio = str(job.get("aspect_ratio") or "auto").strip() or "auto"
    quality = str(job.get("quality") or "medium").strip().lower()
    background = str(job.get("background") or "auto").strip().lower()
    output_format = str(job.get("output_format") or "png").strip().lower()
    photo_file_ids = [str(x or "").strip() for x in (job.get("photo_file_ids") or []) if str(x or "").strip()]
    photo_urls = [str(x or "").strip() for x in (job.get("photo_urls") or []) if str(x or "").strip()]
    if str(os.getenv("NABEX_GPT_IMAGE_26_TELEGRAM_ENABLED") or "").strip().lower() not in {"1", "true", "yes", "on"}:
        raise GPTImage26PreflightError("GPT Image 2.6 Telegram integration is disabled")
    _, debit = await asyncio.to_thread(_telegram_image26_charge_row, job)
    if debit is None:
        raise GPTImage26PreflightError("GPT Image 2.6 Telegram debit is not confirmed")
    status_msg_id = await tg_send_message(chat_id, f"⏳ GPT Image 2.6 {model}: задача принята в обработку…")
    refs = await _prepare_nano_banana_2_lite_reference_urls(
        user_id=user_id, photo_urls=photo_urls[:16], photo_file_ids=photo_file_ids[:16], max_refs=16
    ) if mode == "image_to_image" else []
    out_bytes, ext = await handle_gpt_image_26_kie(
        prompt,
        model=model,
        mode=mode,
        source_image_urls=refs,
        aspect_ratio=aspect_ratio,
        resolution="1K",
        quality=quality,
        background=background,
        output_format=output_format,
        before_submit=before_provider_submit,
        on_task_id=on_provider_task_id,
        resume_task_id=str(job.get("resume_task_id") or ""),
    )
    await moderation.review_bytes(out_bytes, video=False)
    token = await register_dl2k_slot(chat_id, user_id, out_bytes)
    await tg_send_photo_bytes(
        chat_id,
        out_bytes,
        caption=f"✅ GPT Image 2.6 {model} • 1K",
        reply_markup=await result_keyboard(job, "gpt_image_26", (
            "prompt", "mode", "model", "aspect_ratio", "quality", "background", "output_format", "photo_file_ids",
        ), keyboard=_download_keyboard(token, "1K")),
        filename=f"gpt_image_26_{model}.{ext or 'png'}",
        mime_type=_image_mime_type(ext or "png"),
    )
    if status_msg_id:
        try:
            await tg_edit_message_text(chat_id, status_msg_id, "✅ GPT Image 2.6: готово")
        except Exception:
            pass


def _telegram_nb3_charge(job: Dict[str, Any]) -> NB3Charge:
    billing_user_id = int(job.get("billing_user_id") or resolve_billing_user_id(int(job.get("user_id") or 0)) or 0)
    return NB3Charge(
        user_id=billing_user_id,
        ref_id=str(job.get("charge_ref_id") or ""),
        amount=int(job.get("charge_tokens") or 0),
        fingerprint=str(job.get("charge_fingerprint") or ""),
        model=str(job.get("model") or "nano-banana-3"),
        resolution=str(job.get("resolution") or "1K"),
    )


async def settle_telegram_nb3_failure(job: Dict[str, Any]) -> None:
    charge = _telegram_nb3_charge(job)
    await asyncio.to_thread(verify_nb3_charge, billing_supabase, charge)
    await asyncio.to_thread(
        refund_nb3_once,
        billing_supabase,
        charge,
        meta={"stage": "confirmed_provider_failure", "surface": "telegram"},
    )
    if int(job.get("chat_id") or 0):
        await tg_send_message(
            int(job["chat_id"]),
            f"✅ Nano Banana 3: подтверждённая ошибка провайдера. Возвращено {charge.amount} токен(а).",
        )


async def process_telegram_nano_banana_3_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id=None,
    on_provider_task_complete=None,
    before_provider_submit=None,
) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    prompt = str(job.get("prompt") or "").strip()
    mode = str(job.get("mode") or "text_to_image").strip().lower()
    resolution = str(job.get("resolution") or "1K").strip().upper()
    aspect_ratio = str(job.get("aspect_ratio") or "auto").strip() or "auto"
    background = str(job.get("background") or "auto").strip().lower()
    output_format = str(job.get("output_format") or "png").strip().lower()
    photo_file_ids = [str(x or "").strip() for x in (job.get("photo_file_ids") or []) if str(x or "").strip()]
    photo_urls = [str(x or "").strip() for x in (job.get("photo_urls") or []) if str(x or "").strip()]
    charge = _telegram_nb3_charge(job)
    await asyncio.to_thread(verify_nb3_charge, billing_supabase, charge)
    status_msg_id = await tg_send_message(chat_id, f"⏳ Nano Banana 3: задача в обработке…\nРазрешение: {resolution}\nФормат: {aspect_ratio}")
    refs = await _prepare_nano_banana_2_lite_reference_urls(
        user_id=user_id, photo_urls=photo_urls[:14], photo_file_ids=photo_file_ids[:14], max_refs=14
    ) if mode == "image_to_image" else []
    saved_task = {"id": str(job.get("resume_task_id") or "").strip()}

    async def _save_task(task_id: str):
        saved_task["id"] = str(task_id or "").strip()
        if on_provider_task_id is not None:
            result = on_provider_task_id(saved_task["id"])
            if hasattr(result, "__await__"):
                await result

    async def _save_usage(task: dict):
        if on_provider_task_complete is None:
            return
        from nano_banana_3_usage import normalize_usage
        usage = normalize_usage(task, expected_task_id=saved_task["id"], resolution=resolution)
        result = on_provider_task_complete(usage)
        if hasattr(result, "__await__"):
            await result

    out_bytes, ext = await handle_nano_banana_3_kie(
        prompt,
        mode=mode,
        source_image_urls=refs,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        background=background,
        output_format=output_format,
        before_submit=before_provider_submit,
        on_task_id=_save_task,
        on_task_complete=_save_usage,
        resume_task_id=str(job.get("resume_task_id") or ""),
    )
    await moderation.review_bytes(out_bytes, video=False)
    token = await register_dl2k_slot(chat_id, user_id, out_bytes)
    await tg_send_photo_bytes(
        chat_id,
        out_bytes,
        caption=f"✅ Готово (Nano Banana 3 • {resolution})",
        reply_markup=await result_keyboard(job, "nano_banana_3", (
            "prompt", "mode", "resolution", "aspect_ratio", "background", "output_format", "photo_file_ids",
        ), keyboard=_download_keyboard(token, resolution)),
        filename=f"nano_banana_3.{ext or 'png'}",
        mime_type=_image_mime_type(ext or "png"),
    )
    if status_msg_id:
        try:
            await tg_edit_message_text(chat_id, status_msg_id, "✅ Nano Banana 3: готово")
        except Exception:
            pass


async def _process_image26_queue_job(job: Dict[str, Any], **callbacks):
    if str(job.get("kind") or "") == "telegram_gpt_image_26_run":
        return await process_telegram_gpt_image_26_job(job, **callbacks)
    return await process_workspace_image_job(job, **callbacks)


async def _settle_image26_queue_failure(job: Dict[str, Any]):
    if str(job.get("kind") or "") == "telegram_gpt_image_26_run":
        return await settle_telegram_image26_failure(job)
    return await settle_image26_failure(job)


async def _process_nb3_queue_job(job: Dict[str, Any], **callbacks):
    if str(job.get("kind") or "") == "telegram_nano_banana_3_run":
        return await process_telegram_nano_banana_3_job(job, **callbacks)
    return await process_workspace_image_job(job, **callbacks)


async def _settle_nb3_queue_failure(job: Dict[str, Any]):
    if str(job.get("kind") or "") == "telegram_nano_banana_3_run":
        return await settle_telegram_nb3_failure(job)
    return await settle_nb3_failure(job)


async def main() -> None:
    if MIDJOURNEY_TG_QUEUE_NAME == WORKSPACE_IMAGE_QUEUE_NAME:
        raise RuntimeError("MIDJOURNEY_TG_QUEUE_NAME must be different from WORKSPACE_IMAGE_QUEUE_NAME")
    if WORKSPACE_NB2LITE_QUEUE_NAME == MIDJOURNEY_TG_QUEUE_NAME:
        raise RuntimeError("WORKSPACE_NB2LITE_QUEUE_NAME must be different from MIDJOURNEY_TG_QUEUE_NAME")
    if WORKSPACE_SEEDREAM5_QUEUE_NAME == MIDJOURNEY_TG_QUEUE_NAME:
        raise RuntimeError("WORKSPACE_SEEDREAM5_QUEUE_NAME must be different from MIDJOURNEY_TG_QUEUE_NAME")
    if WORKSPACE_GPT_IMAGE2_QUEUE_NAME == MIDJOURNEY_TG_QUEUE_NAME:
        raise RuntimeError("WORKSPACE_GPT_IMAGE2_QUEUE_NAME must be different from MIDJOURNEY_TG_QUEUE_NAME")

    same_gpt_image2_queue = WORKSPACE_GPT_IMAGE2_QUEUE_NAME == WORKSPACE_IMAGE_QUEUE_NAME
    if same_gpt_image2_queue:
        print(
            "[workspace_image] WARNING: WORKSPACE_GPT_IMAGE2_QUEUE_NAME equals WORKSPACE_IMAGE_QUEUE_NAME; "
            "GPT Image 2 will share the common image queue.",
            flush=True,
        )

    same_nb2lite_queue = WORKSPACE_NB2LITE_QUEUE_NAME == WORKSPACE_IMAGE_QUEUE_NAME
    if same_nb2lite_queue:
        print(
            "[workspace_image] WARNING: WORKSPACE_NB2LITE_QUEUE_NAME equals WORKSPACE_IMAGE_QUEUE_NAME; "
            "Nano Banana 2 Lite will share the common image queue.",
            flush=True,
        )

    same_seedream5_queue = WORKSPACE_SEEDREAM5_QUEUE_NAME == WORKSPACE_IMAGE_QUEUE_NAME
    if same_seedream5_queue:
        print(
            "[workspace_image] WARNING: WORKSPACE_SEEDREAM5_QUEUE_NAME equals WORKSPACE_IMAGE_QUEUE_NAME; "
            "Seedream 5.0 Pro will share the common image queue.",
            flush=True,
        )

    print(
        f"[workspace_image] worker started "
        f"workspace_queue={WORKSPACE_IMAGE_QUEUE_NAME} image_concurrency={WORKSPACE_IMAGE_CONCURRENCY} "
        f"gpt_image2_queue={WORKSPACE_GPT_IMAGE2_QUEUE_NAME} gpt_image2_concurrency={WORKSPACE_GPT_IMAGE2_CONCURRENCY} "
        f"nb2lite_queue={WORKSPACE_NB2LITE_QUEUE_NAME} nb2lite_concurrency={WORKSPACE_NB2LITE_CONCURRENCY} "
        f"seedream5_queue={WORKSPACE_SEEDREAM5_QUEUE_NAME} seedream5_concurrency={WORKSPACE_SEEDREAM5_CONCURRENCY} "
        f"midjourney_queue={MIDJOURNEY_TG_QUEUE_NAME} midjourney_tg_concurrency={MIDJOURNEY_TG_CONCURRENCY}",
        flush=True,
    )

    if IMAGE26_QUEUE in {WORKSPACE_IMAGE_QUEUE_NAME, WORKSPACE_GPT_IMAGE2_QUEUE_NAME, WORKSPACE_NB2LITE_QUEUE_NAME, WORKSPACE_SEEDREAM5_QUEUE_NAME, MIDJOURNEY_TG_QUEUE_NAME}:
        raise RuntimeError("GPT Image 2.6 reliable queue must be isolated")

    if NB3_QUEUE in {IMAGE26_QUEUE, WORKSPACE_IMAGE_QUEUE_NAME, WORKSPACE_GPT_IMAGE2_QUEUE_NAME, WORKSPACE_NB2LITE_QUEUE_NAME, WORKSPACE_SEEDREAM5_QUEUE_NAME, MIDJOURNEY_TG_QUEUE_NAME}:
        raise RuntimeError("Nano Banana 3 reliable queue must be isolated")

    consumers = [
        *([consume_nano_pro()] if os.getenv("NANO_PRO_RELIABLE_WORKER") == "1" else []),
        nb3_worker(
            _process_nb3_queue_job,
            settle_failure=_settle_nb3_queue_failure,
            enabled=nb3_worker_enabled(),
        ),
        image26_worker(_process_image26_queue_job, settle_failure=_settle_image26_queue_failure),
        _consume_queue(
            queue_name=WORKSPACE_IMAGE_QUEUE_NAME,
            sem=image_sem,
            processor=_process_workspace_image_queue_job,
            queue_label="workspace_image",
        ),
        _consume_queue(
            queue_name=MIDJOURNEY_TG_QUEUE_NAME,
            sem=midjourney_tg_sem,
            processor=_process_midjourney_tg_queue_job,
            queue_label="midjourney_tg",
        ),
    ]
    if not same_gpt_image2_queue:
        consumers.append(
            _consume_queue(
                queue_name=WORKSPACE_GPT_IMAGE2_QUEUE_NAME,
                sem=gpt_image2_sem,
                processor=_process_workspace_image_queue_job,
                queue_label="gpt_image2",
            )
        )
    if not same_nb2lite_queue:
        consumers.append(
            _consume_queue(
                queue_name=WORKSPACE_NB2LITE_QUEUE_NAME,
                sem=nb2lite_sem,
                processor=_process_workspace_image_queue_job,
                queue_label="nb2lite",
            )
        )
    if not same_seedream5_queue:
        consumers.append(
            _consume_queue(
                queue_name=WORKSPACE_SEEDREAM5_QUEUE_NAME,
                sem=seedream5_sem,
                processor=_process_workspace_image_queue_job,
                queue_label="seedream5",
            )
        )

    from app.services.trend_model_consumer import run_model_group
    # Website GPT Image jobs use the common image pool. Respect Seedream's
    # configured queue alias: one group per actual semaphore, not per label.
    image_trend_models = ['gpt_image_2_kie']
    if same_seedream5_queue:
        image_trend_models.append('seedream_5_pro')
    else:
        consumers.append(run_model_group('seedream5', ['seedream_5_pro'], seedream5_sem, WORKSPACE_SEEDREAM5_CONCURRENCY))
    consumers.append(run_model_group('image', image_trend_models, image_sem, WORKSPACE_IMAGE_CONCURRENCY))
    await asyncio.gather(*consumers)


if __name__ == "__main__":
    from app.services.supabase_fallback import supabase_connection_fallback

    with supabase_connection_fallback(
        os.getenv("SUPABASE_URL", ""),
        os.getenv("SITEIMAGE_SUPABASE_FALLBACK_URL", ""),
        worker="workspace_image",
    ):
        asyncio.run(main())
