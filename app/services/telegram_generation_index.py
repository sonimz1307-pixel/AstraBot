"""Bounded opt-in index of confirmed Telegram image queue submissions.

The index contains only model and opaque internal job IDs. It never writes
provider submission state, modifies the queue, or decides billing outcomes.
"""
import math
from datetime import datetime, timezone
from uuid import UUID

from queue_redis import get_redis

TTL_SECONDS = 7 * 86400
MAX_ENTRIES = 30
MODELS = {
    "nano-banana-3": ("telegram_nano_banana_3_run", "nano_banana_3", "astrabot:nb3:submission:", "Nano Banana 3"),
    "gpt-image-2.6-flare": ("telegram_gpt_image_26_run", "gpt_image_26", "astrabot:image26:submission:", "GPT Image 2.6 Flare"),
    "gpt-image-2.6-sunburst": ("telegram_gpt_image_26_run", "gpt_image_26", "astrabot:image26:submission:", "GPT Image 2.6 Sunburst"),
}


def index_key(chat_id, user_id):
    if type(chat_id) is not int or type(user_id) is not int or user_id <= 0 or chat_id != user_id:
        raise ValueError("private owner required")
    return f"astrabot:tg:generation-index:v1:{user_id}"


def _canonical_job_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("invalid job ID")
    if str(UUID(value)) != value:
        raise ValueError("invalid job ID")
    return value


async def record_confirmed_image_job(chat_id, user_id, job):
    key = index_key(chat_id, user_id)
    model = job.get("model")
    if model not in MODELS:
        raise ValueError("unsupported model")
    kind, provider, _, _ = MODELS[model]
    job_id = _canonical_job_id(job.get("job_id"))
    if (job.get("kind") != kind or job.get("provider") != provider
            or job.get("generation_id") != job_id
            or type(job.get("user_id")) is not int or job["user_id"] != user_id
            or type(job.get("chat_id")) is not int or job["chat_id"] != chat_id):
        raise ValueError("invalid owner or job")
    redis = await get_redis()
    await redis.eval("""
        local t=redis.call('TIME')
        local now=tonumber(t[1])+tonumber(t[2])/1000000
        local ttl=tonumber(ARGV[2])
        redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now-ttl)
        redis.call('ZADD',KEYS[1],'NX',now,ARGV[1])
        local n=redis.call('ZCARD',KEYS[1])
        if n>tonumber(ARGV[3]) then
          redis.call('ZREMRANGEBYRANK',KEYS[1],0,n-tonumber(ARGV[3])-1)
        end
        redis.call('EXPIRE',KEYS[1],ttl)
        return 1
    """, 1, key, model + ":" + job_id, TTL_SECONDS, MAX_ENTRIES)


def _status(state):
    if state is None:
        return "Запрос принят; текущий статус не подтверждён"
    if state == "submitting":
        return "Отправка проверяется"
    if isinstance(state, str) and state.startswith("task:") and len(state) > 5:
        return "Передано провайдеру; результат не подтверждён"
    if isinstance(state, str) and state.startswith("failed:"):
        return "Ошибка задачи; возврат не подтверждён"
    if state == "terminal":
        return "Обработка завершена; результат не подтверждён"
    return "Статус не подтверждён"


async def read_confirmed_image_jobs(chat_id, user_id, limit=10):
    key = index_key(chat_id, user_id)
    if type(limit) is not int or not 1 <= limit <= MAX_ENTRIES:
        raise ValueError("invalid limit")
    redis = await get_redis()
    seconds, micros = await redis.time()
    now = float(seconds) + float(micros) / 1000000
    rows = await redis.zrevrangebyscore(key, now, now - TTL_SECONDS, start=0, num=limit, withscores=True)
    metadata = []
    state_keys = []
    for member, stamp in rows:
        model, sep, job_id = member.partition(":")
        if not sep or model not in MODELS or not math.isfinite(stamp):
            raise ValueError("invalid index")
        job_id = _canonical_job_id(job_id)
        _, _, prefix, title = MODELS[model]
        state_keys.append(prefix + job_id)
        metadata.append((title, stamp))
    if not metadata:
        return []
    states = await redis.mget(state_keys)
    if len(states) != len(metadata):
        raise ValueError("invalid state response")
    return [
        {"model": title, "status": _status(state),
         "created_at": datetime.fromtimestamp(stamp, timezone.utc).strftime("%d.%m %H:%M UTC")}
        for (title, stamp), state in zip(metadata, states)
    ]


def format_telegram_image_jobs(items):
    lines = ["", "Telegram — недавние запросы фото (до 7 дней)"]
    lines.extend(f'{item["model"]} · {item["status"]} · {item["created_at"]}' for item in items)
    if not items:
        lines.append("Нет индексированных запросов. Это не полная история Telegram.")
    return "\n".join(lines)
