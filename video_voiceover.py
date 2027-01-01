"""Durable text-to-video voiceover. Video Studio and the Telegram mini app share one result."""

import asyncio
import hashlib
import hmac
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from app.services.eleven_tts import ElevenTTS, ElevenTTSTaskFailed, KIE_TTS_VOICE_IDS, KIE_TTS_VOICES
from app.services.video_editor_service import (
    _apply_audio_pipeline,
    _download_generation_to_temp,
    _download_storage_bytes,
    _download_upload_to_temp,
    _upload_storage_bytes,
    build_workspace_video_access_urls,
    get_workspace_generation_row,
    get_workspace_upload_row,
    probe_media,
    utc_now_iso,
)
from billing_db import resolve_billing_user_id, supabase
from seedance_standard_toapis import enqueue

TABLE = "video_voiceover_jobs"
QUEUE = "video_voiceover"
AUDIO_BUCKET = "workspace-voiceover-audio"
MAX_DURATION_SEC = 60
MAX_TEXT_LENGTH = 4000


def token_rate():
    raw = os.getenv("NABEX_VIDEO_VOICEOVER_TOKENS_PER_1000_CHARS", "")
    return int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 4 else 0


def enabled():
    return (
        os.getenv("NABEX_VIDEO_VOICEOVER_ENABLED") == "1"
        and supabase is not None and token_rate() > 0
    )


def options():
    return {"enabled": enabled(), "voices": KIE_TTS_VOICES if enabled() else [],
            "max_duration_sec": MAX_DURATION_SEC, "max_text_length": MAX_TEXT_LENGTH}


def result_keyboard(generation_id):
    """Link to a completed generation; the editor checks its owner on open."""
    if not enabled():
        return None
    base = (os.getenv("NABEX_VIDEO_VOICEOVER_PUBLIC_URL") or os.getenv("PUBLIC_BASE_URL") or "").strip()
    try:
        target = urlsplit(base)
        generation_id = str(UUID(str(generation_id)))
    except ValueError:
        return None
    if target.scheme != "https" or not target.hostname or target.username or target.password:
        return None
    url = urlunsplit((target.scheme, target.netloc, "/workspace/video-editor-v2",
                      urlencode({"mode": "voiceover", "generation_id": generation_id}), ""))
    return {"inline_keyboard": [[{"text": "Озвучить это видео", "web_app": {"url": url}}]]}


async def telegram_result_keyboard(*, chat_id, user_id, job_id, video_url, provider, model, duration_sec=None, reviewed_file=None):
    """Make a Telegram-only result available in the user's workspace without a new generation."""
    if not job_id or not chat_id or chat_id <= 0 or chat_id != user_id:
        return None
    if duration_sec is not None and duration_sec > MAX_DURATION_SEC:
        return None
    generation_id = str(uuid5(NAMESPACE_URL, f"nabex:voiceover:telegram:{user_id}:{model}:{job_id}"))
    keyboard = result_keyboard(generation_id)
    if keyboard is None:
        return None
    try:
        async with asyncio.timeout(30):
            row = await asyncio.to_thread(get_workspace_generation_row, user_id, generation_id)
            if row:
                return keyboard if row.get("status") == "completed" and row.get("storage_path") and not row.get("deleted_at") else None
            if reviewed_file is None:
                await _store_telegram_result(generation_id, user_id, video_url, provider, model, duration_sec)
            else:
                await _store_telegram_result(generation_id, user_id, video_url, provider, model, duration_sec, reviewed_file=reviewed_file)
    except Exception as exc:
        # The optional editor link must never block delivery of a finished video.
        print(f"Voiceover source archive unavailable: {type(exc).__name__}", flush=True)
        return None
    return keyboard


async def _store_telegram_result(generation_id, user_id, video_url, provider, model, duration_sec, *, reviewed_file=None):
    from app.routers import web_workspace_api as workspace

    if reviewed_file is None:
        path, size, mime_type = await workspace._download_video_to_tempfile(video_url)
    else:
        path, size, mime_type = str(reviewed_file), reviewed_file.stat().st_size, "video/mp4"
    try:
        stored = await asyncio.to_thread(
            workspace._upload_workspace_video_file,
            local_path=path, user_id=user_id, generation_id=generation_id, content_type=mime_type,
        )
    finally:
        if reviewed_file is None:
            Path(path).unlink(missing_ok=True)
    now = utc_now_iso()
    values = {
        "id": generation_id, "user_id": str(user_id), "provider": provider, "model": model,
        "mode": "edit", "origin": "workspace_edit", "prompt": "Ролик из Telegram",
        "status": "completed", "storage_path": stored["storage_path"], "duration_sec": duration_sec,
        "file_size_bytes": stored.get("file_size_bytes") or size,
        "mime_type": stored.get("mime_type") or mime_type, "completed_at": now, "updated_at": now,
    }
    await asyncio.to_thread(
        lambda: supabase.table("workspace_video_generations")
        .upsert(values, on_conflict="id", ignore_duplicates=True).execute(),
    )


def get_job(job_id, user_id=None):
    query = supabase.table(TABLE).select("*").eq("id", job_id)
    if user_id is not None:
        query = query.eq("user_id", user_id)
    rows = query.limit(1).execute().data
    return rows[0] if rows else None


def _source(user_id, source_type, source_id):
    if source_type == "generation":
        row = get_workspace_generation_row(user_id, source_id)
        if row and str(row.get("status") or "").lower() in {"completed", "succeeded", "success"}:
            return row
    elif source_type == "upload":
        row = get_workspace_upload_row(user_id, source_id)
        if row and row.get("file_type") == "video":
            return row
    raise ValueError("Исходное видео не найдено или ещё не готово.")


def quote(user_id, source_type, source_id, text, voice_id):
    text = text.strip()
    if not text or len(text) > MAX_TEXT_LENGTH:
        raise ValueError("Введите текст для озвучки длиной до 4000 символов.")
    if voice_id not in KIE_TTS_VOICE_IDS:
        raise ValueError("Выберите голос из списка.")
    row = _source(user_id, source_type, source_id)
    if float(row.get("duration_sec") or 0) > MAX_DURATION_SEC:
        raise ValueError("Озвучка поддерживает видео до 60 секунд.")
    billable_blocks = (len(text) + 999) // 1000
    return billable_blocks * token_rate()


async def launch(user_id, job_id, fields, quoted_tokens):
    row = await asyncio.to_thread(get_job, job_id, user_id)
    if row is None:
        cost = await asyncio.to_thread(
            quote, user_id, fields["source_type"], fields["source_id"], fields["text"], fields["voice_id"],
        )
        if cost != quoted_tokens:
            raise ValueError("Получите актуальную стоимость перед запуском.")
        billing_id = await asyncio.to_thread(resolve_billing_user_id, user_id)
        values = {"id": job_id, "user_id": user_id, "billing_user_id": billing_id, "cost_tokens": cost, **fields}
        await asyncio.to_thread(
            lambda: supabase.table(TABLE).upsert(values, on_conflict="id", ignore_duplicates=True).execute(),
        )
        row = await asyncio.to_thread(get_job, job_id, user_id)
    if row is None or row["cost_tokens"] != quoted_tokens or any(row[k] != value for k, value in fields.items()):
        raise ValueError("Этот номер уже связан с другой заявкой. Обновите параметры.")
    await _enqueue_queued(row)
    return row


async def _enqueue_queued(row):
    if row["status"] == "queued":
        await enqueue({"kind": QUEUE, "job_id": row["id"]}, QUEUE)


async def resume(job_id, user_id):
    row = await asyncio.to_thread(get_job, job_id, user_id)
    if row is not None:
        await _enqueue_queued(row)
    return row


def public_status(row):
    result = {name: row.get(name) for name in ("id", "status", "cost_tokens", "error_message")}
    result["refunded_tokens"] = row["cost_tokens"] if row.get("refunded_at") else 0
    if row["status"] == "completed":
        result.update(build_workspace_video_access_urls(storage_path=row["output_path"], fallback_url=None))
    return result


def _update(job_id, fields, *, reserve=False):
    query = supabase.table(TABLE).update(fields).eq("id", job_id).eq("status", "processing")
    if reserve:
        query = query.is_("submission_started_at", "null")
    return bool(query.execute().data)


def _settle(job_id, action):
    return supabase.rpc("nabex_video_voiceover_balance", {"p_id": job_id, "p_action": action}).execute().data


def callback_signature(job_id):
    secret = os.getenv("NABEX_VIDEO_VOICEOVER_CALLBACK_SECRET") or os.getenv("WORKSPACE_AUTH_SECRET")
    if not secret:
        raise RuntimeError("Не настроен секрет обратного вызова озвучки.")
    return hmac.new(secret.encode(), f"video-voiceover:{job_id}".encode(), hashlib.sha256).hexdigest()


def callback_url(job_id):
    base = (os.getenv("NABEX_VIDEO_VOICEOVER_PUBLIC_URL") or os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
    origin = urlsplit(base)
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.path or origin.query or origin.fragment:
        raise RuntimeError("Для обратного вызова озвучки нужен публичный HTTPS-адрес API.")
    return f"{base}/api/video-editor-v2/voiceover/callback/{job_id}/{callback_signature(job_id)}"


def record_task_id(job_id, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", task_id):
        raise ValueError("Неверный ID задачи озвучки.")
    updated = (supabase.table(TABLE).update({"task_id": task_id}).eq("id", job_id)
               .eq("status", "processing").is_("task_id", "null")
               .not_.is_("submission_started_at", "null").execute().data)
    if updated:
        return True
    row = get_job(job_id)
    return bool(row and row.get("task_id") == task_id)


async def _synthesize(row, *, api_key):
    job_id = row["id"]
    task_id = row.get("task_id")
    notify_url = None
    if not task_id:
        notify_url = callback_url(job_id)
        if not await asyncio.to_thread(_update, job_id, {"submission_started_at": utc_now_iso()}, reserve=True):
            # The provider may have accepted the first POST. Wait for its callback or reuse its recorded ID.
            current = await asyncio.to_thread(get_job, job_id)
            task_id = current.get("task_id") if current else None
            if not task_id:
                raise RuntimeError("Подтверждение создания озвучки ещё не получено.")

    async def persist_task(provider_task_id):
        if not await asyncio.to_thread(record_task_id, job_id, provider_task_id):
            raise RuntimeError("Не удалось сохранить ID озвучки.")

    return await ElevenTTS(api_key=api_key).tts(
        text=row["text"], voice_id=row["voice_id"], model_id="eleven_multilingual_v2",
        output_format="mp3_44100_128", resume_task_id=task_id, on_task_id=persist_task,
        callback_url=notify_url,
    )


def _render(row, audio_path, output_path):
    source = _source(row["user_id"], row["source_type"], row["source_id"])
    with tempfile.TemporaryDirectory(prefix="nabex-voiceover-") as directory:
        download = _download_generation_to_temp if row["source_type"] == "generation" else _download_upload_to_temp
        video = download(source, directory)
        audio = Path(directory) / "speech.mp3"
        audio.write_bytes(_download_storage_bytes(audio_path, bucket=AUDIO_BUCKET))
        output = Path(directory) / "voiceover.mp4"
        try:
            video_duration = float(probe_media(video).get("duration") or 0)
            audio_duration = float(probe_media(str(audio)).get("duration") or 0)
            if not 0 < video_duration <= MAX_DURATION_SEC or audio_duration <= 0:
                raise ValueError("Неверная длина видео или аудио.")
            _apply_audio_pipeline(
                video_path=video, output_path=str(output), original_audio={"volume": row["original_volume"]},
                audio_clips=[{"local_path": str(audio), "audio_end": audio_duration}],
                preserve_video_duration=True,
            )
        except (RuntimeError, ValueError) as exc:
            raise ElevenTTSTaskFailed("Не удалось собрать MP4.") from exc
        _upload_storage_bytes(output_path, output.read_bytes(), "video/mp4")


async def process(job, queue_name):
    if queue_name != QUEUE or job.get("kind") != QUEUE:
        raise ValueError("Неверная очередь озвучки.")
    row = await asyncio.to_thread(get_job, job["job_id"])
    if not row or row["status"] in {"completed", "failed"}:
        return
    mode = os.getenv("NABEX_VIDEO_VOICEOVER_PROVIDER", "").strip()
    api_key = (os.getenv("KIE_API_TOKEN") or os.getenv("KIE_API_KEY") or "").strip() if mode == "kie" else ""
    if not api_key:
        raise RuntimeError("Провайдер озвучки не настроен.")
    job_id = row["id"]
    if await asyncio.to_thread(_settle, job_id, "charge") != "charged":
        return
    paths = f"{row['user_id']}/voiceover/{job_id}"
    audio_path = row.get("audio_path") or paths + "/speech.mp3"
    output_path = paths + "/video.mp4"
    try:
        if not row.get("audio_path"):
            audio = await _synthesize(row, api_key=api_key)
            await asyncio.to_thread(_upload_storage_bytes, audio_path, audio, "audio/mpeg", bucket=AUDIO_BUCKET)
            if not await asyncio.to_thread(_update, job_id, {"audio_path": audio_path}):
                raise RuntimeError("Не удалось подтвердить сохранение звуковой дорожки.")
        await asyncio.to_thread(_render, row, audio_path, output_path)
    except ElevenTTSTaskFailed:
        if await asyncio.to_thread(_settle, job_id, "refund") != "refunded":
            raise RuntimeError("Не удалось подтвердить возврат токенов.")
        return
    if not await asyncio.to_thread(_update, job_id, {"status": "completed", "output_path": output_path}):
        raise RuntimeError("Не удалось подтвердить публикацию MP4.")
