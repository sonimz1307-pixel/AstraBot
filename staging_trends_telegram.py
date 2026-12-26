from hashlib import sha256
from hmac import compare_digest

from fastapi import HTTPException, Request

from app.telegram.workshop import is_workshop_entry, workshop_markup

URL = "https://nabex-backend-stage.onrender.com/staging/trends-preview"
PROMPTS_BUTTON = "📚 Промпты"
WORKSHOP_BUTTON = "🎨 Мастерская трендов"
SECRET_HASH = "e7a13a3375699ad510e1d29d8cdb791789b6d68fa1117fcf85a4dc4435542aa8"


def register(app):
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
        text = str(message.get("text") or "").strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].casefold() if text else ""
        if command == "/start":
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Выберите раздел · Staging",
                "reply_markup": {"keyboard": [[{"text": WORKSHOP_BUTTON}, {"text": PROMPTS_BUTTON}]], "resize_keyboard": True},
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
