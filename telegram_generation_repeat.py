"""Owner-bound result shortcuts and price confirmation for Telegram generations."""
import json
import logging
import re
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from queue_redis import get_redis


_PREFIX = "nabex:tg:generation-repeat"
_RESULT_SECONDS = 24 * 3600
_QUOTE_SECONDS = 3600
_EDIT_HEADER = "Изменение повтора · "
_TOKEN = r"[0-9a-f]{32}"


def _id(*parts):
    return uuid5(NAMESPACE_URL, ":".join((_PREFIX, *map(str, parts)))).hex


async def _read(redis, kind, user_id, token):
    raw = await redis.get(f"{_PREFIX}:{kind}:{user_id}:{token}")
    return json.loads(raw) if raw else None


async def _save(redis, kind, user_id, token, payload, *, ttl, once=False):
    return await redis.set(
        f"{_PREFIX}:{kind}:{user_id}:{token}",
        json.dumps(payload, ensure_ascii=False),
        ex=ttl, nx=once,
    )


async def result_keyboard(job, route, fields, *, keyboard=None):
    """Keep the completed result deliverable if storing the optional shortcuts fails."""
    chat_id, user_id = int(job.get("chat_id") or 0), int(job.get("user_id") or 0)
    job_id = str(job.get("job_id") or "")
    if chat_id != user_id or user_id <= 0 or not job_id:
        return keyboard
    token = _id("result", user_id, route, job_id)
    recipe = {"route": route, "params": {field: job[field] for field in fields if field in job}}
    try:
        await _save(await get_redis(), "result", user_id, token, recipe, ttl=_RESULT_SECONDS)
    except Exception:
        logging.warning("Telegram result shortcuts could not be stored")
        return keyboard
    rows = list((keyboard or {}).get("inline_keyboard") or [])
    return {"inline_keyboard": rows + [[
        {"text": "🔁 Повторить", "callback_data": f"genagain:open:{token}"},
        {"text": "✏️ Изменить и повторить", "callback_data": f"genagain:edit:{token}"},
    ]]}


def magi2_result_key(user_id, generation_id):
    return f"nabex:magi2:telegram:repeat:{user_id}:{generation_id}"


async def magi2_completed_markup(user_id, generation_id, draft, *, keyboard=None):
    existing = {"reply_markup": keyboard} if keyboard else {}
    if not isinstance(draft, dict) or not re.fullmatch(r"[0-9a-f-]{32,36}", str(generation_id)):
        return existing
    try:
        redis = await get_redis()
        await redis.set(magi2_result_key(user_id, generation_id), json.dumps(draft), ex=_RESULT_SECONDS)
    except Exception:
        return existing
    rows = list((keyboard or {}).get("inline_keyboard") or [])
    return {"reply_markup": {"inline_keyboard": rows + [
        [{"text": "🔁 Повторить", "callback_data": f"magi2:again:{generation_id}"}],
        [{"text": "✏️ Изменить и повторить", "callback_data": f"magi2:edit:{generation_id}"}],
    ]}}


def _owner(message, sender):
    chat = message.get("chat") or {}
    user_id = sender.get("id")
    return user_id if type(user_id) is int and user_id > 0 and chat.get("id") == user_id and chat.get("type") == "private" else None


async def _dispatch(redis, user_id, recipe, event_id, send, launch, *, intent_id=None, quoted=None):
    root = intent_id or _id("intent", user_id, event_id)

    async def authorize(label, amount, note="", *, unit="ток."):
        try:
            value = Decimal(str(amount))
        except InvalidOperation:
            value = Decimal("NaN")
        if not value.is_finite() or value < 0:
            await send(user_id, "Не удалось получить цену. Запуск недоступен.")
            return False
        price = {"amount": format(value.normalize(), "f"), "unit": unit}
        display = f"{price['amount'].replace('.', ',')} {unit}"
        if intent_id is None or price != quoted:
            if intent_id and await _read(redis, "claim", user_id, root):
                await send(user_id, "Это подтверждение уже обработано. Статус можно проверить в чате.")
                return False
            quote_id = _id("quote", user_id, root, price["amount"], unit)
            await _save(redis, "quote", user_id, quote_id, {
                "recipe": recipe, "price": price, "intent_id": root,
            }, ttl=_QUOTE_SECONDS, once=True)
            message = f"{label}\nСтоимость: {display}"
            if note:
                message += f"\n{note}"
            if intent_id is not None:
                message = "Цена изменилась. Подтвердите новую стоимость.\n\n" + message
            await send(user_id, message, reply_markup={"inline_keyboard": [[
                {"text": f"Подтвердить · {display}", "callback_data": f"genagain:run:{quote_id}"},
            ]]})
            return False
        if await _save(redis, "claim", user_id, root, True, ttl=_RESULT_SECONDS, once=True):
            return True
        await send(user_id, "Это подтверждение уже обработано. Статус можно проверить в чате.")
        return False

    try:
        await launch(user_id, recipe, intent_id, authorize)
    except Exception:
        logging.exception("Telegram generation repeat could not be processed")
        if intent_id:
            await send(user_id, "Статус запуска требует проверки. Повторное нажатие не создаст ещё одну задачу.")
        else:
            await send(user_id, "Не удалось подготовить повтор. Токены не списаны.")


async def handle_callback(callback, send, launch):
    data = str(callback.get("data") or "")
    if not data.startswith("genagain:"):
        return False
    match = re.fullmatch(rf"genagain:(open|edit|run):({_TOKEN})", data)
    user_id = _owner(callback.get("message") or {}, callback.get("from") or {})
    if not match or not user_id or not callback.get("id"):
        return True
    action, token = match.groups()
    redis = await get_redis()
    entry = await _read(redis, "quote" if action == "run" else "result", user_id, token)
    if not entry:
        await send(user_id, "Эта задача или её подтверждение больше недоступны.")
    elif action == "edit":
        await send(user_id, f"{_EDIT_HEADER}{token}\n"
                            "Ответьте новым текстом или приложите новый референс для модели с референсами.",
                   reply_markup={"force_reply": True})
    elif action == "run":
        await _dispatch(redis, user_id, entry["recipe"], "callback:" + str(callback["id"]), send, launch,
                        intent_id=entry["intent_id"], quoted=entry.get("price"))
    else:
        await _dispatch(redis, user_id, entry, "callback:" + str(callback["id"]), send, launch)
    return True


async def handle_message(message, send, launch):
    reply = message.get("reply_to_message") or {}
    if not (reply.get("from") or {}).get("is_bot"):
        return False
    match = re.match(rf"{re.escape(_EDIT_HEADER)}({_TOKEN})\n", str(reply.get("text") or ""))
    if not match:
        return False
    user_id = _owner(message, message.get("from") or {})
    if not user_id or not message.get("message_id"):
        return True
    redis = await get_redis()
    recipe = await _read(redis, "result", user_id, match[1])
    if not recipe:
        await send(user_id, "Эта задача больше недоступна для повтора.")
        return True
    text = str(message.get("text") or message.get("caption") or "").strip()
    photos = message.get("photo") or []
    if not text and not photos:
        await send(user_id, "Пришлите новый текст или фото.")
        return True
    if text:
        recipe["edited_text"] = text
    if photos:
        recipe["edited_photo"] = photos[-1]["file_id"]
    await _dispatch(redis, user_id, recipe, "message:" + str(message["message_id"]), send, launch)
    return True
