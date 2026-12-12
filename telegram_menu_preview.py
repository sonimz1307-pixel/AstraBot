import json
import os
from pathlib import Path
from secrets import compare_digest
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

import main as bot
from app.services.music_pricing import render_music_tariffs
from app.services.sunoapi_client import SUNOAPI_MODELS


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
NOTICE = "Тестовый просмотр. Генерации и списания отключены."
PHOTO_MODELS = {"GPT Image 2.6 Flare", "GPT Image 2.6 Sunburst", "Nano Banana 3", "Seedream 5.0 Pro"}
MUSIC_PAGE = Path(__file__).with_name("webapp_music.html")


def _music_url() -> str | None:
    # Use this Render web service's public origin, rather than the bot's normal WebApp URL.
    try:
        origin = urlsplit(os.getenv("RENDER_EXTERNAL_URL", "").strip())
    except ValueError:
        return None
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.netloc != origin.hostname
        or not origin.hostname.endswith(".onrender.com")
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
    ):
        return None
    return f"https://{origin.hostname}/webapp/music"


def _music_notice(data: dict) -> str:
    try:
        payload = json.loads(str(data.get("data") or ""))
    except ValueError:
        return NOTICE
    if isinstance(payload, dict) and payload.get("type") == "music_settings" and payload.get("ai") == "suno":
        model = str(payload.get("suno_model") or "").strip().upper()
        if model in SUNOAPI_MODELS:
            return f"Выбрана версия Suno {model}.\n{NOTICE}"
    return NOTICE


async def _telegram(method: str, payload: dict) -> None:
    token = os.getenv("NABEX_TELEGRAM_PREVIEW_BOT_TOKEN", "").strip()
    if not token:
        raise HTTPException(status_code=503, detail="Preview bot is not configured.")
    try:
        async with ClientSession(timeout=ClientTimeout(total=10)) as session:
            async with session.post(f"https://api.telegram.org/bot{token}/{method}", json=payload) as response:
                if response.status == 200 and (await response.json()).get("ok") is True:
                    return
    except (ClientError, TimeoutError, ValueError):
        pass
    raise HTTPException(status_code=502, detail="The preview bot could not reply.")


@app.get("/health")
@app.get("/api/workspace/health")
async def health():
    return {"ok": True, "service": "telegram_menu_preview"}


@app.get("/webapp/music", response_class=HTMLResponse)
async def music():
    html = render_music_tariffs(MUSIC_PAGE.read_text(encoding="utf-8"))
    return HTMLResponse(
        html.replace("<body>", '<body data-telegram-menu-preview="1">', 1),
        headers={"Cache-Control": "no-store"},
    )


@app.post("/webhook/{secret}")
async def webhook(secret: str, request: Request):
    expected = os.getenv("NABEX_TELEGRAM_PREVIEW_WEBHOOK_SECRET", "").strip()
    if not expected or not compare_digest(secret.encode(), expected.encode()):
        return Response(status_code=403)
    try:
        update = await request.json()
    except ValueError:
        return Response(status_code=400)

    chat_id, user_id = bot._telegram_update_actor(update)
    if not chat_id or chat_id != user_id:
        return {"ok": True}

    callback = update.get("callback_query")
    if isinstance(callback, dict):
        if callback.get("id"):
            await _telegram("answerCallbackQuery", {
                "callback_query_id": str(callback["id"]),
                "text": "Доступен только просмотр меню.",
            })
        return {"ok": True}

    message = update.get("message")
    if not isinstance(message, dict) or (message.get("chat") or {}).get("type") != "private":
        return {"ok": True}
    text = bot._telegram_message_text(message)
    title = text.lstrip("✨🍌 ").strip()
    command = text.partition(" ")[0].partition("@")[0]
    notice = NOTICE
    keyboard = None
    if text in {"Фото будущего", "📸 Фото будущего"}:
        keyboard = bot._photo_future_menu_keyboard()
    elif text == "Seedream":
        keyboard = bot._photo_seedream_menu_keyboard()
    elif title in PHOTO_MODELS:
        keyboard = bot._photo_gpt_image_2_kie_menu_keyboard()
        notice = f"{title}\n{notice}"
    elif command == "/start" or text == "⬅️ Назад":
        rows = [[{"text": "Фото будущего"}]]
        if music_url := _music_url():
            rows.append([{"text": "🎵 Музыка будущего", "web_app": {"url": music_url}}])
        keyboard = {"keyboard": rows, "resize_keyboard": True}
    elif isinstance(message.get("web_app_data"), dict):
        notice = _music_notice(message["web_app_data"])

    reply = {"chat_id": chat_id, "text": notice}
    if keyboard is not None:
        reply["reply_markup"] = keyboard
    await _telegram("sendMessage", reply)
    return {"ok": True}
