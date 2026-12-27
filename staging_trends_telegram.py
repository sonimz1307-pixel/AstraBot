from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
import re

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from staging_voice import install_model, voice_reply
from fastapi.responses import HTMLResponse

from app.telegram.workshop import is_workshop_entry, workshop_markup

URL = "https://nabex-backend-stage.onrender.com/staging/trends-preview"
PROMPTS_BUTTON = "📚 Промпты"
WORKSHOP_BUTTON = "🎨 Мастерская трендов"
ACCOUNT_BUTTON = "👤 Кабинет"
ACCOUNT_URL = "https://nabex-backend-stage.onrender.com/staging/account"
SECRET_HASH = "e7a13a3375699ad510e1d29d8cdb791789b6d68fa1117fcf85a4dc4435542aa8"


def register(app):
    @app.on_event("startup")
    async def start_local_speech_model():
        import asyncio

        async def prepare():
            try:
                await run_in_threadpool(install_model)
            except (OSError, ValueError):
                return

        app.state.staging_voice_model_task = asyncio.create_task(prepare())

    def tariff_preview(source: str, title: str, *, dark: bool = False) -> HTMLResponse:
        html = (Path(__file__).parent / source).read_text(encoding="utf-8")
        articles = re.findall(r"<article\b[^>]*>(.*?)</article>", html, flags=re.S)
        cards = []
        for name in ("Pulse", "Nexus"):
            article = next(item for item in articles if f">{name}<" in item)
            benefits = re.search(r"<ul\b[^>]*>(.*?)</ul>", article, flags=re.S)
            if benefits is None:
                raise RuntimeError(f"Missing benefits for {name}")
            cards.append(f"<section><h2>{name}</h2><ul>{benefits.group(1)}</ul></section>")
        theme = ' class="dark"' if dark else ''
        return HTMLResponse(
            f'<!doctype html><html lang="ru"{theme}><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{title} · Staging</title>"
            "<style>:root{color-scheme:light dark;--page:#fff;--card:#f5f7fa;"
            "--ink:#182230;--line:#8793a2}"
            ":root.dark{color-scheme:dark;--page:#17212b;--card:#202e3b;"
            "--ink:#f5f7fa;--line:#6d8297}"
            "@media(prefers-color-scheme:dark){:root{--page:#17212b;--card:#202e3b;"
            "--ink:#f5f7fa;--line:#6d8297}}"
            "html{background:var(--page);color:var(--ink)}"
            "body{font:1rem/1.55 system-ui;margin:24px auto;padding:0 18px;"
            "max-width:640px}section{background:var(--card);border:1px solid var(--line);"
            "border-radius:12px;padding:0 16px;margin:16px 0}</style>"
            f"<main><h1>{title} · Staging</h1>{''.join(cards)}</main></html>"
        )

    @app.get("/staging/tariffs", response_class=HTMLResponse)
    def staging_tariffs():
        return tariff_preview("web_workspace_frontend/tariffs.html", "Тарифы NABEX")

    @app.get("/staging/account", response_class=HTMLResponse)
    def staging_account():
        return tariff_preview("webapp_account.html", "Кабинет NABEX", dark=True)

    @app.post("/staging/telegram/trends")
    async def trends_webhook(request: Request):
        header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not compare_digest(sha256(header.encode()).hexdigest(), SECRET_HASH):
            raise HTTPException(403, "Invalid staging webhook secret")
        update = await request.json()
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if chat.get("type") != "private" or not chat.get("id"):
            return {"ok": True}
        voice = message.get("voice")
        if isinstance(voice, dict):
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": await run_in_threadpool(voice_reply, voice),
            }
        text = str(message.get("text") or "").strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].casefold() if text else ""
        if command == "/start":
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Выберите раздел · Staging",
                "reply_markup": {
                    "keyboard": [[{"text": WORKSHOP_BUTTON}, {"text": PROMPTS_BUTTON}], [{"text": ACCOUNT_BUTTON}]],
                    "resize_keyboard": True,
                },
            }
        if command == "/account" or text.casefold() in {ACCOUNT_BUTTON.casefold(), "кабинет"}:
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Кабинет · Staging",
                "reply_markup": {"inline_keyboard": [[{
                    "text": "Открыть кабинет",
                    "web_app": {"url": ACCOUNT_URL},
                }]]},
            }
        if command == "/prompts" or text.casefold() in {PROMPTS_BUTTON.casefold(), "промпты", "готовые промты"}:
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Готовые промты · Staging",
                "reply_markup": {"inline_keyboard": [[{
                    "text": "Открыть готовые промты",
                    "web_app": {"url": f"{URL}/prompts"},
                }]]},
            }
        if is_workshop_entry(text):
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Мастерская трендов · Staging",
                "reply_markup": workshop_markup(URL),
            }
        return {"ok": True}
