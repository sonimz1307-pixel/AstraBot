"""Shared Video Studio and Telegram dubbing jobs and balance lifecycle."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx

import seed_audio_toapis as provider
import seedance_standard_toapis as queue
from app.services.video_editor_service import create_workspace_upload_record
from billing_db import get_balance, resolve_billing_user_id, supabase

TABLE = "video_dubbing_jobs"
JOB_KIND = "video_dubbing"
QUEUE_NAME = "toapis_video_dubbing"


def enabled():
    return os.getenv("NABEX_VIDEO_DUBBING_ENABLED", "").strip() == "1" and supabase is not None


def get_job(job_id, user_id=None):
    query = supabase.table(TABLE).select("*").eq("id", str(job_id))
    if user_id is not None:
        query = query.eq("user_id", int(user_id))
    rows = query.limit(1).execute().data or []
    return rows[0] if rows else None


def completed_history(user_id, offset, limit):
    rows = (
        supabase.table(TABLE)
        .select("id,target_language,duration_sec,created_at")
        .eq("user_id", int(user_id))
        .eq("status", "completed")
        .order("created_at", desc=True)
        .order("id", desc=True)
        .range(offset, offset + limit)
        .execute().data or []
    )
    return {"items": rows[:limit], "has_more": len(rows) > limit}


def _update(job_id, fields, *, status=None):
    query = supabase.table(TABLE).update(fields).eq("id", job_id)
    if status:
        query = query.eq("status", status)
    query.execute()


def prepare(user_id, raw, filename, mime_type, language, *, chat_id=None):
    if language not in provider.TARGET_LANGUAGES:
        raise ValueError("Выберите доступный язык перевода.")
    if Path(filename).suffix.lower() not in {".mp4", ".mov"}:
        raise ValueError("Загрузите видео в формате MP4 или MOV.")
    if not 0 < len(raw) <= provider.MAX_INPUT_BYTES:
        raise ValueError("Размер видео должен быть до 20 МБ.")
    upload = create_workspace_upload_record(user_id=user_id, filename=filename, content_type=mime_type, raw_bytes=raw)
    if upload["file_type"] != "video" or not upload["has_audio"]:
        raise ValueError("Для перевода нужно видео со звуковой дорожкой.")
    width, height, fps = upload["width"], upload["height"], upload["fps"]
    if not width or not height or not 0.4 <= width / height <= 2.5 or not 12 <= fps <= 60 or max(width, height) > 1920 or min(width, height) > 1080:
        raise ValueError("Поддерживается видео до 1080p с частотой 12–60 кадров/с.")
    seconds, tokens = provider.quote(upload["duration_sec"])
    row = {
        "id": str(uuid4()), "user_id": int(user_id), "billing_user_id": int(resolve_billing_user_id(user_id)),
        "source_upload_id": upload["id"], "target_language": language, "duration_sec": seconds,
        "cost_tokens": tokens, "chat_id": chat_id, "status": "quoted",
    }
    supabase.table(TABLE).insert(row).execute()
    return row


def public_status(row):
    public = {k: row.get(k) for k in ("id", "status", "target_language", "duration_sec", "cost_tokens", "error_message")}
    public["refunded_tokens"] = row["cost_tokens"] if row.get("refunded_at") else 0
    if row["status"] == "completed":
        public.update(video_url=row["video_url"], subtitles_url=row["subtitles_url"])
    return public


async def launch(user_id, job_id, quoted_tokens):
    row = await asyncio.to_thread(get_job, job_id, user_id)
    if not row:
        raise LookupError("Заявка на перевод не найдена.")
    if quoted_tokens != row["cost_tokens"]:
        raise ValueError("Стоимость изменилась. Получите новую цену.")
    if row["status"] not in {"quoted", "queued"}:
        return row
    if row["status"] == "quoted":
        expires = datetime.fromisoformat(row["created_at"]) + timedelta(hours=1)
        if datetime.now(timezone.utc) >= expires:
            raise ValueError("Цена устарела. Загрузите видео заново.")
        balance = await asyncio.to_thread(get_balance, user_id)
        if balance < row["cost_tokens"]:
            raise ValueError("Недостаточно токенов.")
        await asyncio.to_thread(_update, str(job_id), {"status": "queued"}, status="quoted")
    try:
        await queue.enqueue({"kind": JOB_KIND, "job_id": str(job_id)}, QUEUE_NAME)
    except Exception as error:
        raise queue.ToAPIsPending("Не удалось подтвердить постановку в очередь") from error
    return await asyncio.to_thread(get_job, job_id, user_id)


def _settle(job_id, action):
    return supabase.rpc("nabex_video_dubbing_balance", {"p_id": job_id, "p_action": action}).execute().data


async def process(job_id, deliver):
    from app.services.workspace_worker_jobs import _workspace_upload_url

    row = await asyncio.to_thread(get_job, job_id)
    if not row or row["status"] == "quoted":
        return
    if row["status"] not in {"completed", "failed"}:
        if not os.getenv(provider.KEY_ENV, "").strip():
            raise provider.DubbingPending("Seed Audio не настроен на воркере")
        charge = await asyncio.to_thread(_settle, job_id, "charge")
        if charge == "charged":
            async def persist_task(accepted):
                await asyncio.to_thread(_update, job_id, {"task_id": accepted}, status="processing")

            try:
                source = None if row["task_id"] else await asyncio.to_thread(
                    _workspace_upload_url, row["user_id"], row["source_upload_id"],
                )
                video, subtitles = await provider.dub(source, row["target_language"], job_id, row["task_id"], persist_task)
                try:
                    await provider.read_subtitles(subtitles)
                except ValueError as error:
                    raise provider.DubbingFailed("ToAPIs вернул пустые субтитры") from error
                except httpx.HTTPStatusError as error:
                    if error.response.status_code in {404, 410}:
                        raise provider.DubbingFailed("Файл субтитров недоступен") from error
                    raise
            except provider.DubbingFailed:
                if await asyncio.to_thread(_settle, job_id, "refund") != "refunded":
                    raise RuntimeError("Video dubbing refund was not confirmed")
            else:
                await asyncio.to_thread(_update, job_id, {
                    "status": "completed", "video_url": video, "subtitles_url": subtitles,
                }, status="processing")
        elif charge not in {"insufficient", "refunded", "inactive"}:
            raise RuntimeError("Video dubbing debit was not confirmed")
        row = await asyncio.to_thread(get_job, job_id)
    if row and row.get("chat_id"):
        await deliver(row)
