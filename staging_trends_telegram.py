from hashlib import sha256
from hmac import compare_digest

from fastapi import HTTPException, Request

URL = "https://nabex-backend-stage.onrender.com/staging/trends-preview"
LABEL = "🎨 Мастерская трендов"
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
        if text in {"/trends", "/trends@NabexStageBot"}:
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": f"Закрытая тестовая витрина NABEX\n{URL}",
                "reply_markup": {"keyboard": [[{"text": LABEL}]], "resize_keyboard": True},
            }
        if text == LABEL:
            return {
                "method": "sendMessage",
                "chat_id": chat["id"],
                "text": "Закрытая тестовая витрина NABEX",
                "reply_markup": {"inline_keyboard": [[{"text": "Открыть Мастерскую трендов", "web_app": {"url": URL}}]]},
            }
        return {"ok": True}
