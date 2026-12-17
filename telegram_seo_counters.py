"""Bounded Redis counters for tagged Telegram start events; no user IDs."""
import asyncio
import hashlib
import os
from datetime import datetime, timedelta, timezone

from telegram_seo_attribution import SEO_SOURCES

PREFIX = "nabex:seo:tg:v1"
REPORT_DAYS = 30
MAX_EVENT_AGE = 7
TIMEOUT = 1.0

# One atomic operation; event identifier is a digest of Telegram update_id,
# not a user or chat identifier. All keys are separate from queues/billing.
RECORD_SCRIPT = """
local a = redis.call('TYPE', KEYS[1]).ok
local b = redis.call('TYPE', KEYS[2]).ok
if a ~= 'none' and a ~= 'set' then return redis.error_reply('bad dedup type') end
if b ~= 'none' and b ~= 'hash' then return redis.error_reply('bad counter type') end
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then return 0 end
redis.call('HINCRBY', KEYS[2], ARGV[2], 1)
redis.call('SADD', KEYS[1], ARGV[1])
redis.call('EXPIREAT', KEYS[1], ARGV[3])
redis.call('EXPIREAT', KEYS[2], ARGV[4])
return 1
"""


def _utcnow():
    return datetime.now(timezone.utc)


def event_bucket(update, now):
    if not isinstance(update, dict):
        return None
    uid = update.get("update_id")
    message = update.get("message")
    if type(uid) is not int or uid < 0 or not isinstance(message, dict):
        return None
    stamp = message.get("date")
    if type(stamp) is not int:
        return None
    try:
        dt = datetime.fromtimestamp(stamp, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    if dt < now - timedelta(days=MAX_EVENT_AGE) or dt > now + timedelta(minutes=5):
        return None
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return day, hashlib.sha256(str(uid).encode("ascii")).hexdigest()


async def _write(source, update, redis_factory, now):
    if source not in SEO_SOURCES:
        return False
    event = event_bucket(update, now)
    if event is None:
        return False
    day, digest = event
    date = day.date().isoformat()
    redis = await redis_factory()
    return bool(await redis.eval(
        RECORD_SCRIPT, 2, PREFIX + ":seen:" + date, PREFIX + ":day:" + date,
        digest, source, int((day + timedelta(days=9)).timestamp()),
        int((day + timedelta(days=91)).timestamp()),
    ))


async def count_seo_start(source, update, *, logger, redis_factory=None, now=None):
    if os.getenv("NABEX_SEO_COUNTERS_ENABLED", "").strip() != "1":
        return False
    try:
        if redis_factory is None:
            from queue_redis import get_redis
            redis_factory = get_redis
        return await asyncio.wait_for(
            _write(source, update, redis_factory, now or _utcnow()), TIMEOUT
        )
    except Exception:
        # Never delay bot operations beyond the bounded timeout or emit IDs.
        try:
            logger.warning("nabex_seo_counter unavailable")
        except Exception:
            pass
        return False


async def _read(redis_factory, now):
    redis = await redis_factory()
    end = now.date()
    start = end - timedelta(days=REPORT_DAYS - 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(REPORT_DAYS)]
    pipe = redis.pipeline(transaction=False)
    for day in days:
        pipe.hgetall(PREFIX + ":day:" + day)
    values = await pipe.execute()
    counts = dict.fromkeys(sorted(SEO_SOURCES), 0)
    for bucket in values:
        for key, value in bucket.items():
            source = key.decode("ascii") if isinstance(key, bytes) else key
            if source in counts:
                n = int(value)
                if n < 0:
                    raise ValueError("invalid counter")
                counts[source] += n
    return {"ok": True, "kind": "tagged_start_events", "timezone": "UTC",
            "start": days[0], "end": days[-1], "as_of": now.isoformat(),
            "days_with_events": sum(bool(v) for v in values),
            "total": sum(counts.values()), "sources": counts,
            "historical_backfill": False}


async def read_seo_counts(*, redis_factory=None, now=None):
    if redis_factory is None:
        from queue_redis import get_redis
        redis_factory = get_redis
    return await asyncio.wait_for(_read(redis_factory, now or _utcnow()), TIMEOUT)
