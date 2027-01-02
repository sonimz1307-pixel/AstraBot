"""Midjourney video confirmation for Nabex Stage Bot using test-only media and billing."""

import asyncio
from base64 import b64decode
import json
import logging
import os
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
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
        await authorize(f"Midjourney Video · 5 сек. · {requested}", cost, "Тестовый MP4. Списание только с отдельного тестового баланса.")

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


FIXTURE_DIR = Path(__file__).parent / "tests" / "fixtures"
DEBIT = """
local balance = tonumber(redis.call('HGET', KEYS[1], 'balance') or '1000')
if redis.call('HEXISTS', KEYS[1], ARGV[1]) == 1 then return {0, balance} end
local cost = tonumber(ARGV[2])
if balance < cost then return {-1, balance} end
local next_balance = balance - cost
redis.call('HSET', KEYS[1], 'balance', next_balance, ARGV[1], cost)
return {1, next_balance}
"""


def _deliver_fixture(user_id, quality, cost, video):
    width, height = {"480p": (854, 480), "720p": (1280, 720)}[quality]
    caption = f"Midjourney · staging · 5 сек. · {quality}\nСписано {cost} тестовых ток."
    boundary = f"nabex-{uuid4().hex}"
    fields = {"chat_id": user_id, "caption": caption, "duration": 5, "width": width, "height": height}
    body = b"".join(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        for key, value in fields.items()
    )
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"video\"; filename=\"midjourney-{quality}.mp4\""
        "\r\nContent-Type: video/mp4\r\n\r\n"
    ).encode() + video + f"\r\n--{boundary}--\r\n".encode()
    request = Request(
        f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendVideo",
        data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urlopen(request, timeout=12) as response:
            result = json.load(response)
    except (URLError, OSError, ValueError):
        raise RuntimeError("Staging Telegram did not confirm MP4 delivery") from None
    if not result.get("ok") or not result.get("result", {}).get("video"):
        raise RuntimeError("Staging Telegram did not return a video")
    return result["result"]["message_id"]


async def confirm_fixture(callback, quote, redis):
    quality = quote["recipe"]["params"]["quality"]
    cost = toapis_midjourney.video_cost(quality)
    if cost is None:
        return None
    intent_id = quote["intent_id"]
    user_id = int(callback["from"]["id"])
    wallet = f"nabex:stage:midjourney-video:wallet:{user_id}"
    debit_field = f"debit:{intent_id}"
    mp4_field = f"mp4:{intent_id}"
    outcome = {}

    async def send(uid, text, *, reply_markup=None):
        if reply_markup:
            outcome.update(method="sendMessage", chat_id=uid, text=text, reply_markup=reply_markup)
        else:
            outcome.update(method="answerCallbackQuery", callback_query_id=callback["id"], text=text)

    async def launch(uid, recipe, confirmed_id, authorize):
        if confirmed_id != intent_id or recipe["params"]["quality"] != quality:
            raise RuntimeError("Staging Midjourney quote mismatch")
        if not await authorize(f"Midjourney Video · 5 сек. · {quality}", cost):
            return

        fixture = b64decode((FIXTURE_DIR / f"midjourney-stage-{quality}.mp4.b64").read_bytes(), validate=True)
        task_id = f"tsk_vid_{intent_id}"
        output_url = f"https://midjourney-stage.invalid/{intent_id}/{quality}.mp4"
        provider_tier = {"480p": "standard", "720p": "720p"}[quality]
        submits = 0

        async def mock_request(method, path, payload=None):
            nonlocal submits
            if (method, path) == ("POST", "generations/video"):
                if payload["batch_size"] != 1 or payload["video_type"] != provider_tier:
                    raise RuntimeError("Wrong Midjourney video billing tier or batch")
                submits += 1
                return {"id": task_id}
            if (method, path) == ("GET", task_id):
                return {"status": "completed", "video_urls": [output_url]}
            raise RuntimeError("Unmocked Midjourney staging request")

        created = await toapis_midjourney.animate(
            "https://midjourney-stage.invalid/source.jpg", "Test fixture", quality=quality, request=mock_request,
        )
        result = await toapis_midjourney.get_task(created["job_id"], request=mock_request)
        if submits != 1 or result.get("output", {}).get("video_urls") != [output_url]:
            raise RuntimeError("Staging ToAPIs did not return exactly one fixture")

        debit, balance = await redis.eval(DEBIT, 1, wallet, debit_field, cost)
        if debit != 1:
            await send(uid, "Уже обработано или закончились тестовые токены.")
            return
        message_id = await asyncio.to_thread(_deliver_fixture, uid, quality, cost, fixture)
        await redis.hset(wallet, mp4_field, message_id)
        logger.info("midjourney stage confirmed quality=%s debit=%d balance=%d submissions=%d mp4=%d message_id=%d",
                    quality, cost, balance, submits, 1, message_id)
        await send(uid, f"Тестовый MP4 отправлен · {quality}.")

    await repeat.handle_callback(callback, send, launch)
    if outcome.get("text", "").startswith("Это подтверждение уже обработано"):
        debit, message_id, balance = await redis.hmget(wallet, debit_field, mp4_field, "balance")
        logger.info("midjourney stage replay quality=%s debit=%s balance=%s mp4=%d message_id=%s",
                    quality, debit, balance, int(bool(message_id)), message_id)
    return outcome or None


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
        if data.startswith("genagain:run:") and callback.get("id"):
            redis = await repeat.get_redis()
            token = data.split(":")[-1]
            if len(token) == 32 and all(char in "0123456789abcdef" for char in token):
                quote = await repeat._read(redis, "quote", int(chat["id"]), token)
                if quote and quote.get("recipe", {}).get("route") == "midjourney_stage_video":
                    return await confirm_fixture(callback, quote, redis)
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
