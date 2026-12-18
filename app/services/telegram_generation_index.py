"""Bounded opt-in index of confirmed Telegram queue submissions.

The index contains only model and opaque internal job IDs. It never writes
provider submission state, modifies the queue, or decides billing outcomes.
"""
import math
import asyncio
import os
from datetime import datetime, timezone
from uuid import UUID

from queue_redis import get_redis, get_reliable_job_state
from happywan_config import HAPPYWAN_QUEUE_NAME

TTL_SECONDS = 7 * 86400
MAX_ENTRIES = 30
MODELS = {
    "nano-banana-3": ("telegram_nano_banana_3_run", "nano_banana_3", "astrabot:nb3:submission:", "Nano Banana 3"),
    "gpt-image-2.6-flare": ("telegram_gpt_image_26_run", "gpt_image_26", "astrabot:image26:submission:", "GPT Image 2.6 Flare"),
    "gpt-image-2.6-sunburst": ("telegram_gpt_image_26_run", "gpt_image_26", "astrabot:image26:submission:", "GPT Image 2.6 Sunburst"),
}

MUSIC_JOB_TYPES = {"music", "music_piapi", "music_suno"}
VOICE_JOB_TYPE = "tg_tts"

VIDEO_MODELS = {
    "happywan": ("happywan_video", "tg_happywan_video_run", "HappyWan"),
    "wan3": ("wan3_video", "tg_wan3_video_run", "Wan 3.0"),
    "seedance25": ("seedance25_video", "", "Seedance 2.5"),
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
    await _record_member(key, model + ":" + job_id)


async def record_confirmed_video_job(chat_id, user_id, job):
    key = index_key(chat_id, user_id)
    model = job.get("provider_kind")
    if model not in VIDEO_MODELS:
        raise ValueError("unsupported video model")
    kind, worker_kind, _ = VIDEO_MODELS[model]
    job_id = job.get("job_id")
    if (not isinstance(job_id, str) or len(job_id) != 32
            or UUID(job_id).hex != job_id
            or job.get("type") != kind or job.get("kind") != worker_kind
            or type(job.get("user_id")) is not int or job["user_id"] != user_id
            or type(job.get("chat_id")) is not int or job["chat_id"] != chat_id):
        raise ValueError("invalid owner or video job")
    await _record_member(key, model + ":" + job_id)


async def record_confirmed_music_job(chat_id, user_id, job):
    key = index_key(chat_id, user_id)
    job_id = job.get("job_id")
    ai = str(job.get("ai") or "").strip().lower()
    if (not isinstance(job_id, str) or len(job_id) != 32
            or UUID(job_id).hex != job_id
            or job.get("type") not in MUSIC_JOB_TYPES
            or ai not in ("suno", "udio")
            or type(job.get("user_id")) is not int or job["user_id"] != user_id
            or type(job.get("chat_id")) is not int or job["chat_id"] != chat_id):
        raise ValueError("invalid owner or music job")
    await _record_member(key, "music:" + ai + ":" + job_id)


async def record_confirmed_voice_job(chat_id, user_id, job):
    key = index_key(chat_id, user_id)
    job_id = job.get("job_id")
    prefix = "tg_tts:" + str(user_id) + ":"
    suffix = job_id[len(prefix):] if isinstance(job_id, str) and job_id.startswith(prefix) else ""
    if (len(suffix) != 32 or UUID(suffix).hex != suffix
            or job.get("type") != VOICE_JOB_TYPE or job.get("kind") != "tg_tts_run"
            or type(job.get("user_id")) is not int or job["user_id"] != user_id
            or type(job.get("chat_id")) is not int or job["chat_id"] != chat_id):
        raise ValueError("invalid owner or voice job")
    await _record_member(key, "voice:elevenlabs:" + suffix)


async def _record_member(key, member):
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
    """, 1, key, member, TTL_SECONDS, MAX_ENTRIES)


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


async def _video_status(model, job_id):
    # Seedance submission acceptance is not a provider result.
    if model == "seedance25":
        return "Запрос принят; текущий статус не подтверждён"
    queue_name = HAPPYWAN_QUEUE_NAME if model == "happywan" else (
        os.getenv("WAN3_QUEUE_NAME", "wan3").strip() or "wan3"
    )
    try:
        state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
    except Exception:
        return "Статус не подтверждён"
    if not isinstance(state, dict):
        return "Статус не подтверждён"
    terminal = state.get("terminal")
    if terminal == "completed":
        return "Обработка завершена; доставка не проверена"
    if terminal == "failed":
        return "Ошибка задачи; возврат не подтверждён"
    if terminal == "manual_review":
        return "Требуется сверка"
    if state.get("task_id") or state.get("phase") == "provider_running":
        return "Передано провайдеру; результат не подтверждён"
    if state.get("phase") == "provider_submission_started":
        return "Отправка проверяется"
    return "Запрос принят; текущий статус не подтверждён"


async def read_confirmed_image_jobs(chat_id, user_id, limit=10, *, category_filter="all"):
    # Original internal function name retained for compatibility.
    key = index_key(chat_id, user_id)
    if type(limit) is not int or not 1 <= limit <= MAX_ENTRIES:
        raise ValueError("invalid limit")
    if category_filter not in ("all", "image", "video", "music", "voice"):
        raise ValueError("invalid category filter")
    redis = await get_redis()
    seconds, micros = await redis.time()
    now = float(seconds) + float(micros) / 1000000
    rows = await redis.zrevrangebyscore(key, now, now - TTL_SECONDS, start=0, num=limit if category_filter == "all" else MAX_ENTRIES, withscores=True)
    metadata = []
    state_keys = []
    for member, stamp in rows:
        model, sep, job_id = member.partition(":")
        if not sep or not math.isfinite(stamp):
            raise ValueError("invalid index")
        if model in MODELS:
            job_id = _canonical_job_id(job_id)
            if category_filter not in ("all", "image"):
                continue
            _, _, prefix, title = MODELS[model]
            state_keys.append(prefix + job_id)
            metadata.append((model, job_id, title, stamp, len(state_keys)-1, "image"))
        elif model in VIDEO_MODELS and len(job_id) == 32 and UUID(job_id).hex == job_id:
            if category_filter not in ("all", "video"):
                continue
            metadata.append((model, job_id, VIDEO_MODELS[model][2], stamp, None, "video"))
        elif model == "music":
            parts = job_id.split(":")
            if len(parts) != 2 or parts[0] not in ("suno", "udio") or len(parts[1]) != 32 or UUID(parts[1]).hex != parts[1]:
                raise ValueError("invalid music index")
            if category_filter not in ("all", "music"):
                continue
            metadata.append(("music", parts[1], "Suno" if parts[0] == "suno" else "Udio", stamp, None, "music"))
        elif model == "voice":
            parts = job_id.split(":")
            if len(parts) != 2 or parts[0] != "elevenlabs" or len(parts[1]) != 32 or UUID(parts[1]).hex != parts[1]:
                raise ValueError("invalid voice index")
            if category_filter not in ("all", "voice"):
                continue
            metadata.append(("voice", parts[1], "ElevenLabs", stamp, None, "voice"))
        else:
            raise ValueError("invalid index")
        if len(metadata) >= limit:
            break
    if not metadata:
        return []
    states = await redis.mget(state_keys) if state_keys else []
    if len(states) != len(state_keys):
        raise ValueError("invalid state response")

    async def resolve(item):
        model, job_id, title, stamp, state_pos, category = item
        if category in ("music", "voice"):
            status = "Запрос принят; текущий статус не подтверждён"
        elif state_pos is not None:
            status = _status(states[state_pos])
        else:
            try:
                status = await asyncio.wait_for(_video_status(model, job_id), timeout=0.25)
            except Exception:
                status = "Статус не подтверждён"
        return {"model": title, "category": category, "status": status,
                "created_at": datetime.fromtimestamp(stamp, timezone.utc).strftime("%d.%m %H:%M UTC")}

    return list(await asyncio.gather(*(resolve(item) for item in metadata)))


def format_telegram_image_jobs(items, category_filter="all"):
    category_titles = {"image": "Фото", "video": "Видео", "music": "Музыка", "voice": "Озвучка"}
    category_title = category_titles.get(category_filter)
    heading = (f"Telegram — недавние запросы: {category_title} (до 7 дней)"
               if category_title else "Telegram — недавние запросы фото, видео, музыки и озвучки (до 7 дней)")
    lines = ["", heading]
    lines.extend(f'{item["model"]} · {item["status"]} · {item["created_at"]}' for item in items)
    if not items:
        if category_title:
            lines.append(f"В Telegram пока нет индексированных запросов в категории «{category_title}» за последние 7 дней. Старые задачи не импортируются.")
        else:
            lines.append("Нет индексированных запросов. Это не полная история Telegram.")
    return "\n".join(lines)
