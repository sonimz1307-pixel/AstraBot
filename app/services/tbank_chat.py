"""Turn a private Telegram checkout message into its confirmation after settlement."""
import asyncio
import os

import aiohttp

from billing_db import supabase
from queue_redis import get_redis


def _key(order_id):
    return f"nabex:tbank:chat-message:{order_id}"


def _tokens(count):
    if 11 <= count % 100 <= 14:
        word = "токенов"
    elif count % 10 == 1:
        word = "токен"
    elif 2 <= count % 10 <= 4:
        word = "токена"
    else:
        word = "токенов"
    return f"{count} {word}"


def credit_message(tokens, balance):
    return f"✅ Зачислено {_tokens(tokens)}.\nТеперь на балансе {_tokens(balance)}."


async def _edit(chat_id, message_id, text, buttons, *, allow_missing=False):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Не настроено подключение к Telegram.")
    body = {"chat_id": chat_id, "message_id": message_id, "text": text,
            "reply_markup": {"inline_keyboard": buttons}}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as client:
            async with client.post(f"https://api.telegram.org/bot{token}/editMessageText",
                                   json=body, allow_redirects=False) as response:
                data = await response.json(content_type=None)
                status = response.status
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise RuntimeError("Не удалось обновить сообщение в Telegram.") from None
    if isinstance(data, dict):
        reason = str(data.get("description", "")).lower()
        if data.get("ok") is True or (status == 400 and "message is not modified" in reason):
            return
        if allow_missing and (
            (status == 403 and ("blocked" in reason or "deactivated" in reason))
            or (status == 400 and "message to edit not found" in reason)
        ):
            return
    raise RuntimeError(f"Telegram не принял изменение сообщения (HTTP {status}).")


async def register_message(payment_id, chat_id, message_id):
    if chat_id <= 0 or not message_id:
        raise RuntimeError("Не удалось подготовить сообщение для оплаты.")
    # Bind the private message before anyone can see its payment link. The
    # retention exceeds the bank's maximum checkout lifetime of 90 days.
    try:
        redis = await get_redis()
        await redis.set(_key(payment_id.removeprefix("tb-")), f"{chat_id}:{message_id}", ex=120 * 86400)
    except Exception:
        raise RuntimeError("Не удалось сохранить сообщение для оплаты. Попробуй ещё раз.") from None


async def attach_button(payment_id, chat_id, message_id, text, buttons):
    await register_message(payment_id, chat_id, message_id)
    await _edit(chat_id, message_id, text, buttons)


def _credited_balance(user_id):
    row = supabase.table("bot_user_balance").select("balance_tokens").eq(
        "telegram_user_id", user_id).single().execute().data
    return int(row["balance_tokens"])


async def confirm_if_registered(order):
    redis = await get_redis()
    key = _key(order["id"])
    destination = await redis.get(key)
    if not destination:
        return
    chat_id, message_id = map(int, destination.split(":"))
    balance = await asyncio.to_thread(_credited_balance, order["user_id"])
    text = credit_message(order["tokens"], balance)
    # Repeating this edit after a timeout cannot produce a second message.
    await _edit(chat_id, message_id, text, [], allow_missing=True)
    await redis.delete(key)
