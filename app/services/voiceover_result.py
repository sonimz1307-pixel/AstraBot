"""Link completed Telegram videos to the existing workspace voiceover editor."""

import asyncio
import os
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from app.services.video_editor_service import get_workspace_generation_row, utc_now_iso
from billing_db import supabase

MAX_DURATION_SEC = 60


def result_keyboard(generation_id):
    """Link to a completed generation; the editor checks its owner on open."""
    if os.getenv("NABEX_VIDEO_VOICEOVER_ENABLED") == "0":
        return None
    base = (os.getenv("NABEX_VIDEO_VOICEOVER_PUBLIC_URL") or "https://nabex.ru").strip()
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


async def telegram_result_keyboard(*, chat_id, user_id, job_id, video_url, provider, model, duration_sec=None):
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
            await _store_telegram_result(generation_id, user_id, video_url, provider, model, duration_sec)
    except Exception as exc:
        # The optional editor link must never block delivery of a finished video.
        print(f"Voiceover source archive unavailable: {type(exc).__name__}", flush=True)
        return None
    return keyboard


async def _store_telegram_result(generation_id, user_id, video_url, provider, model, duration_sec):
    from app.routers import web_workspace_api as workspace

    path, size, mime_type = await workspace._download_video_to_tempfile(video_url)
    try:
        stored = await asyncio.to_thread(
            workspace._upload_workspace_video_file,
            local_path=path, user_id=user_id, generation_id=generation_id, content_type=mime_type,
        )
    finally:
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


