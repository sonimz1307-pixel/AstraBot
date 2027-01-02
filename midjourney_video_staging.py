"""Nabex Stage Bot entry for checking Midjourney video prices without submitting jobs."""

import logging
import os
from uuid import uuid4

from app.services import toapis_midjourney
import telegram_generation_repeat as repeat


logger = logging.getLogger(__name__)
PRICE_PREFIX = "mjstage:price:"
MODES = {"480p": 4, "720p": 8}
COMMANDS = {"/midjourney_stage", "/midjourney_stage@nabexstagebot", "/start midjourney_stage"}


def enable_prices():
    os.environ.update(
        MIDJOURNEY_PROVIDER="toapis",
        TOAPIS_MIDJOURNEY_VIDEO_480P_TOKENS=str(MODES["480p"]),
        TOAPIS_MIDJOURNEY_VIDEO_720P_TOKENS=str(MODES["720p"]),
    )
    os.environ.pop("TOAPIS_MIDJOURNEY_KEY", None)


async def quote_callback(callback, quality, *, verify=True):
    response = {}

    async def send(user_id, text, *, reply_markup=None):
        response.update(method="sendMessage", chat_id=user_id, text=text, reply_markup=reply_markup)

    async def launch(user_id, recipe, intent_id, authorize):
        requested = recipe["params"]["quality"]
        cost = toapis_midjourney.video_cost(requested)
        if cost is None:
            raise RuntimeError("Midjourney staging price is missing")
        await authorize(f"Midjourney Video · 5 сек. · {requested}", cost, "Проверка цены на staging. Запуск отключён.")

    await repeat.open_confirmation(
        callback, {"route": "midjourney_stage_video", "params": {"quality": quality}}, send, launch,
    )
    button = response.get("reply_markup", {}).get("inline_keyboard", [[{}]])[0][0]
    if not button.get("callback_data", "").startswith("genagain:run:"):
        raise RuntimeError("Midjourney staging confirmation could not be rendered")
    token = button["callback_data"].split(":")[-1]
    redis = await repeat.get_redis()
    stored = await repeat._read(redis, "quote", response["chat_id"], token)
    expected = {"amount": str(MODES[quality]), "unit": "ток."}
    if not stored or stored["price"] != expected or button["text"] != f"Подтвердить · {MODES[quality]} ток.":
        raise RuntimeError("Midjourney staging quote differs from the displayed price")
    logger.info("midjourney stage quote verified quality=%s tokens=%d source=%s", quality, MODES[quality],
                "telegram" if verify else "startup")
    return response


async def check_prices():
    try:
        redis = await repeat.get_redis()
        await redis.ping()
        for quality in MODES:
            actor = 9000000001
            await quote_callback({
                "id": uuid4().hex, "from": {"id": actor},
                "message": {"chat": {"id": actor, "type": "private"}},
            }, quality, verify=False)
    except Exception:
        logger.exception("Midjourney staging price check failed")


async def handle(update, pilot_id):
    callback = update.get("callback_query") or {}
    if callback:
        chat = (callback.get("message") or {}).get("chat") or {}
        sender = callback.get("from") or {}
        if chat.get("type") != "private" or str(chat.get("id")) != str(sender.get("id")) or str(chat.get("id")) != pilot_id:
            return None
        data = str(callback.get("data") or "")
        if data.startswith(PRICE_PREFIX) and data[len(PRICE_PREFIX):] in MODES and callback.get("id"):
            return await quote_callback(callback, data[len(PRICE_PREFIX):])
        if data.startswith("genagain:run:"):
            redis = await repeat.get_redis()
            token = data.split(":")[-1]
            if len(token) == 32 and all(char in "0123456789abcdef" for char in token):
                quote = await repeat._read(redis, "quote", int(chat["id"]), token)
                if quote and quote.get("recipe", {}).get("route") == "midjourney_stage_video":
                    return {"method": "answerCallbackQuery", "callback_query_id": callback["id"],
                            "text": "Тест цены завершён. Генерация отключена."}
        return None

    message = update.get("message") or {}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    if chat.get("type") != "private" or str(chat.get("id")) != str(sender.get("id")) or str(chat.get("id")) != pilot_id:
        return None
    if str(message.get("text") or "").strip().casefold() not in COMMANDS:
        return None
    return {
        "method": "sendMessage", "chat_id": chat["id"], "text": "Midjourney Video · staging. Выберите качество.",
        "reply_markup": {"inline_keyboard": [[
            {"text": f"Оживить · {quality}", "callback_data": f"{PRICE_PREFIX}{quality}"}
            for quality in MODES
        ]]},
    }
