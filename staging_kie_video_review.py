import os
from time import time
from uuid import UUID

from queue_redis import _queue_key, get_redis
from staging_video_moderation import enabled


_PENDING = "pending"
_REVIEW_TIMEOUT = 30 * 60
_TICKET_TTL = 7 * 24 * 3600
_CALLBACK = "video_review:"

_CREATE = """
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('HSET', KEYS[1], 'owner', ARGV[1], 'seconds', ARGV[2],
        'digest', ARGV[3], 'deadline', ARGV[4], 'decision', 'pending')
    redis.call('EXPIRE', KEYS[1], ARGV[5])
end
return 1
"""

_DECIDE = """
local current = redis.call('HGET', KEYS[1], 'decision')
if not current then return 'missing' end
if current ~= 'pending' then return current end
if tonumber(ARGV[1]) >= tonumber(redis.call('HGET', KEYS[1], 'deadline')) then
    redis.call('HSET', KEYS[1], 'decision', 'expired')
    return 'expired'
end
if ARGV[2] ~= '' and redis.call('EXISTS', KEYS[2]) == 1 then
    redis.call('HSET', KEYS[1], 'decision', ARGV[2])
    return ARGV[2]
end
return 'pending'
"""


def _job_uuid(job_id):
    raw = str(job_id)
    try:
        identifier = UUID(raw)
        return raw if raw in {str(identifier), identifier.hex} else None
    except ValueError:
        return None


def _ticket_key(job_id):
    return _queue_key("kie-video-review:" + job_id)


def _support_claim_key(job_id):
    return _ticket_key(job_id) + ":support"


def _decode(value):
    return value.decode() if isinstance(value, bytes) else value


def user_keyboard(job_id):
    return {"inline_keyboard": [[{
        "text": "Перепроверить результат", "callback_data": _CALLBACK + "ask:" + job_id,
    }]]}


async def create_ticket(job_id, owner, seconds, digest):
    if not enabled() or not _job_uuid(job_id) or int(owner) <= 0:
        raise ValueError("Invalid staging review ticket")
    redis = await get_redis()
    await redis.eval(
        _CREATE, 1, _ticket_key(job_id), str(owner), str(seconds), digest,
        str(int(time()) + _REVIEW_TIMEOUT), str(_TICKET_TTL),
    )


async def ticket_status(job_id):
    redis = await get_redis()
    result = await redis.eval(_DECIDE, 2, _ticket_key(job_id), _support_claim_key(job_id), str(int(time())), "")
    return _decode(result)


def _support_targets(admin_ids):
    explicit = os.getenv("NABEX_STAGE_MODERATION_SUPPORT_CHAT_ID", "").strip()
    if explicit.lstrip("-").isdigit() and int(explicit):
        return [int(explicit)]
    return sorted(admin_ids)


async def handle_callback(data, *, user_id, chat_id, chat_type, admin_ids, send_message):
    if not enabled() or not data.startswith(_CALLBACK):
        return False
    action, _, job_id = data[len(_CALLBACK):].partition(":")
    if not _job_uuid(job_id):
        return True
    redis = await get_redis()
    key = _ticket_key(job_id)
    support_key = _support_claim_key(job_id)
    values = {_decode(k): _decode(v) for k, v in (await redis.hgetall(key)).items()}
    if not values:
        if chat_type == "private" and chat_id == user_id:
            await send_message(chat_id, "Срок проверки этой заявки истёк.")
        return True
    if action == "ask":
        if chat_type != "private" or chat_id != user_id or str(user_id) != values.get("owner"):
            return True
        if await ticket_status(job_id) != _PENDING:
            await send_message(chat_id, "Проверка по этой заявке уже завершена.")
            return True
        targets = _support_targets(admin_ids)
        if not targets:
            await send_message(chat_id, "Поддержка временно недоступна. Автовозврат по заявке запланирован.")
            return True
        if not await redis.set(support_key, "queued", ex=_TICKET_TTL, nx=True):
            await send_message(chat_id, "Запрос на перепроверку уже зарегистрирован.")
            return True
        keys = {"inline_keyboard": [[
            {"text": "Разрешить", "callback_data": _CALLBACK + "allow:" + job_id},
            {"text": "Отклонить", "callback_data": _CALLBACK + "deny:" + job_id},
        ]]}
        delivered = False
        for target in targets:
            sent = await send_message(
                target, f"Staging · Перепроверка KIE\nЗаявка {job_id}\nТаймкод {values['seconds']} сек.",
                reply_markup=keys,
            )
            delivered = bool(sent) or delivered
        if not delivered:
            await redis.delete(support_key)
            await send_message(chat_id, "Не удалось отправить запрос. Можно повторить попытку.")
            return True
        await send_message(chat_id, "Отправили в поддержку номер заявки и таймкод.")
    elif action in {"allow", "deny"} and user_id in admin_ids:
        targets = _support_targets(admin_ids)
        if chat_id not in targets:
            return True
        chosen = "approved" if action == "allow" else "rejected"
        await redis.eval(_DECIDE, 2, key, support_key, str(int(time())), chosen)
        await send_message(chat_id, "Решение проверки обработано.")
    return True
