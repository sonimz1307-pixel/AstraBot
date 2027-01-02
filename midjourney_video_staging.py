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
from app.services import midjourney_video_billing as midjourney_billing


logger = logging.getLogger(__name__)
PRICE_PREFIX = "mjstage:price:"
MODES = {"480p": 4, "720p": 8}
COMMANDS = {"/midjourney_stage", "/midjourney_stage@nabexstagebot", "/start midjourney_stage"}


def enable_prices():
    os.environ.update(
        TOAPIS_MIDJOURNEY_VIDEO_ENABLED="1",
        TOAPIS_MIDJOURNEY_VIDEO_480P_TOKENS=str(MODES["480p"]),
        TOAPIS_MIDJOURNEY_VIDEO_720P_TOKENS=str(MODES["720p"]),
    )
    os.environ.pop("TOAPIS_MIDJOURNEY_KEY", None)


async def quote_callback(callback, quality, *, verify=True, failure=False):
    response = {}

    async def send(user_id, text, *, reply_markup=None):
        response.update(method="sendMessage", chat_id=user_id, text=text, reply_markup=reply_markup)

    async def launch(user_id, recipe, intent_id, authorize):
        requested = recipe["params"]["quality"]
        cost = toapis_midjourney.video_cost(requested)
        if cost is None:
            raise RuntimeError("Midjourney staging price is missing")
        await authorize(f"Midjourney Video · 5 сек. · {requested}", cost, "Штатное списание с баланса staging. Генерация подменена.")

    await repeat.open_confirmation(
        callback, {"route": "midjourney_stage_video", "params": {"quality": quality, "failure": failure}}, send, launch,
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


async def _advance_fixture(redis, uid, intent_id, quality, cost, failure):
    key = f"nabex:stage:midjourney:run:{intent_id}"
    lock = f"{key}:lock"
    owner = uuid4().hex
    if not await redis.set(lock, owner, ex=120, nx=True):
        return "Заявка обрабатывается. Проверьте статус позже."

    async def save(**updates):
        state.update(updates)
        await redis.set(key, json.dumps(state), ex=7 * 86400)

    try:
        raw = await redis.get(key)
        state = json.loads(raw) if raw else {}
        expected = {"user_id": uid, "quality": quality, "cost": cost, "failure": failure}
        if state and any(state.get(field) != value for field, value in expected.items()):
            raise RuntimeError("Midjourney quote does not match the stored request")
        phase = state.get("phase")
        replay = phase in {"delivered", "refunded"}
        if not phase:
            await save(**expected, phase="charging", submissions=0, polls=0)
        if phase == "charging" or not phase:
            try:
                await asyncio.to_thread(midjourney_billing.settle, uid, intent_id, cost)
            except midjourney_billing.InsufficientMidjourneyBalance:
                await save(phase="no_balance")
                return "Недостаточно тестовых токенов на балансе staging."
            await save(phase="charged")

        task_id = f"tsk_vid_{intent_id}"
        output_url = f"https://midjourney-stage.invalid/{intent_id}/{quality}.mp4"
        expected_tier = {"480p": "standard", "720p": "720p"}[quality]

        async def mock_request(method, path, payload=None):
            if (method, path) == ("POST", "generations/video"):
                if payload["batch_size"] != 1 or payload["video_type"] != expected_tier:
                    raise RuntimeError("Wrong Midjourney tier or batch size")
                await save(submissions=state["submissions"] + 1)
                return {"id": task_id}
            if (method, path) == ("GET", state.get("provider_task_id")):
                await save(polls=state["polls"] + 1)
                if failure:
                    return {"status": "failed"}
                if quality == "720p" and state["polls"] == 1:
                    raise TimeoutError("Simulated poll timeout after acceptance")
                return {"status": "completed", "video_urls": [output_url]}
            raise RuntimeError("Unmocked staging Midjourney request")

        if state["phase"] == "charged":
            await save(phase="submitting")
            created = await toapis_midjourney.animate(
                "https://midjourney-stage.invalid/source.jpg", "Test fixture",
                quality=quality, request=mock_request,
            )
            await save(phase="submitted", provider_task_id=created["job_id"])
        if state["phase"] == "submitted":
            try:
                result = await toapis_midjourney.get_task(state["provider_task_id"], request=mock_request)
            except (TimeoutError, toapis_midjourney.ToAPIsMidjourneyError):
                logger.info("midjourney standard billing pending quality=%s task_id=%s submits=%d polls=%d",
                            quality, state["provider_task_id"], state["submissions"], state["polls"])
                return "Задача сохранена. Нажмите ту же кнопку ещё раз, чтобы проверить статус."
            if result["status"] == "failed":
                await save(phase="refund_pending")
            elif result["status"] == "completed" and result.get("output", {}).get("video_urls") == [output_url]:
                fixture = b64decode(
                    (FIXTURE_DIR / f"midjourney-stage-{quality}.mp4.b64").read_bytes(), validate=True,
                )
                await save(phase="delivery_pending")
                message_id = await asyncio.to_thread(_deliver_fixture, uid, quality, cost, fixture)
                await save(phase="delivered", message_id=message_id)
            else:
                return "Задача ещё обрабатывается. Проверьте статус позже."

        if state["phase"] == "refund_pending":
            await asyncio.to_thread(midjourney_billing.settle, uid, intent_id, cost, refund=True)
            await save(phase="refunded")
        if state["phase"] in {"submitting", "delivery_pending"}:
            return "Операция в неопределённом состоянии. Повторная отправка отключена."
        if state["phase"] == "no_balance":
            return "Недостаточно тестовых токенов. Откройте новую заявку."

        counts = await asyncio.to_thread(midjourney_billing.ledger_counts, uid, intent_id, cost)
        balance = await asyncio.to_thread(midjourney_billing.billing_db.get_balance, uid)
        logger.info(
            "midjourney standard billing %s quality=%s task_id=%s debits=%d refunds=%d cost=%d balance=%d "
            "submits=%d polls=%d message_id=%s",
            "replay" if replay else state["phase"], quality, state.get("provider_task_id"),
            counts[midjourney_billing.DEBIT_REASON], counts[midjourney_billing.REFUND_REASON], cost, balance,
            state["submissions"], state["polls"], state.get("message_id"),
        )
        if replay:
            return "Подтверждение уже обработано. Повторного списания или возврата нет."
        if state["phase"] == "refunded":
            return f"ToAPIs подтвердил отказ. Возвращено {cost} тестовых токенов."
        return f"Тестовый MP4 отправлен · {quality}."
    finally:
        await redis.eval(
            "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end",
            1, lock, owner,
        )


async def confirm_fixture(callback, quote, redis):
    params = quote["recipe"]["params"]
    quality = params["quality"]
    cost = toapis_midjourney.video_cost(quality)
    expected_price = {"amount": str(cost), "unit": "ток."}
    if cost is None or quote["price"] != expected_price:
        return {"method": "answerCallbackQuery", "callback_query_id": callback["id"],
                "text": "Цена изменилась. Откройте новую заявку."}
    intent_id = quote["intent_id"]
    uid = int(callback["from"]["id"])
    failure = params.get("failure", False)
    outcome = {}

    async def send(user_id, text, *, reply_markup=None):
        outcome.update(method="answerCallbackQuery", callback_query_id=callback["id"], text=text)
        if reply_markup:
            outcome.clear()
            outcome.update(method="sendMessage", chat_id=user_id, text=text, reply_markup=reply_markup)

    async def launch(user_id, recipe, confirmed_id, authorize):
        if not await authorize(f"Midjourney Video · 5 сек. · {quality}", cost):
            return
        await send(user_id, await _advance_fixture(redis, user_id, confirmed_id, quality, cost, failure))

    if await repeat._read(redis, "claim", uid, intent_id) and await redis.get(f"nabex:stage:midjourney:run:{intent_id}"):
        await send(uid, await _advance_fixture(redis, uid, intent_id, quality, cost, failure))
    else:
        await repeat.handle_callback(callback, send, launch)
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
        if data == "mjstage:failure:480p" and callback.get("id"):
            return await quote_callback(callback, "480p", failure=True)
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
        ], [{"text": "Проверить отказ · 480p", "callback_data": "mjstage:failure:480p"}]]},
    }
