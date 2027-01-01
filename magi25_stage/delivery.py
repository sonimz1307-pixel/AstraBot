from typing import Any, Dict
import asyncio
from . import seedance_standard_toapis
from worker_gen import tg_send_message, tg_send_video_bytes

async def _deliver_magi2_telegram(job: Dict[str, Any]) -> None:
    from staging_video_moderation import review_url
    label, filename = {
        "magi-2.5": ("MAGI‑2.5", "magi2-5.mp4"),
        "muse-video-2": ("Muse Video 2", "muse-video-2.mp4"),
    }.get(job.get("model"), ("MAGI‑2", "magi2.mp4"))
    from pathlib import Path
    from app.routers import web_workspace_api as workspace
    from billing_db import get_balance

    chat_id = int(job["telegram_chat_id"])
    if chat_id <= 0 or chat_id != int(job["user_id"]):
        raise ValueError("MAGI-2 Telegram destination does not match the job owner")
    generation_id = job["generation_id"]
    if await seedance_standard_toapis.delivery_complete(generation_id):
        return
    row = workspace.get_workspace_generation_row(chat_id, generation_id)
    if row and row["status"] == "completed" and row.get("storage_path"):
        url = workspace._build_workspace_video_access_urls(
            storage_path=row["storage_path"], fallback_url=None, expires_in=86400,
        )["video_url"]
        await review_url(url)
        size = int(row.get("file_size_bytes") or 0)
        if 0 < size < 50_000_000:
            path, downloaded_bytes, _ = await workspace._download_video_to_tempfile(url)
            try:
                if downloaded_bytes >= 50_000_000:
                    if not await tg_send_message(chat_id, f"🎬 {label} готово. Скачать MP4: {url}"):
                        raise RuntimeError("Telegram did not confirm the MAGI-2 link")
                else:
                    with Path(path).open("rb") as content:
                        await tg_send_video_bytes(chat_id, content, filename=filename, caption=f"🎬 {label} готово")
            finally:
                Path(path).unlink(missing_ok=True)
        elif not await tg_send_message(chat_id, f"🎬 {label} готово. Скачать MP4: {url}"):
            raise RuntimeError("Telegram did not confirm the MAGI-2 link")
    elif row and row["status"] == "failed":
        balance = await asyncio.to_thread(get_balance, chat_id)
        message = row.get("error_message") or f"{label} завершился с ошибкой."
        if not await tg_send_message(chat_id, f"{message}\nБаланс NABEX: {balance} ток."):
            raise RuntimeError("Telegram did not confirm the MAGI-2 error message")
    else:
        raise seedance_standard_toapis.ToAPIsPending("MAGI-2 result is not ready for Telegram")
    await seedance_standard_toapis.delivery_complete(generation_id, mark=True)


