"""Privacy-minimized Redis counters for partner campaign landing sessions.

Only aggregate daily counts and short-lived random event digests are stored.
No user IDs, IP addresses, Telegram IDs, cookies or payment data are collected.
"""
import asyncio
import hashlib
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from queue_redis import get_redis

PREFIX = "nabex:partner:campaign:v1"
REPORT_DAYS = 30
DEDUP_DAYS = 9
COUNTER_DAYS = 91
MAX_EVENTS_PER_SOURCE_PER_DAY = 5000
MAX_VALIDATION_REQUESTS_PER_MINUTE = 600
MAX_VALIDATION_REQUESTS_PER_REF_PER_MINUTE = 60
TIMEOUT = 1.0
ALLOWED_SOURCES = frozenset({"telegram", "vk", "blog", "youtube"})

RATE_LIMIT_SCRIPT = """
local global_type = redis.call('TYPE', KEYS[1]).ok
local ref_type = redis.call('TYPE', KEYS[2]).ok
if (global_type ~= 'none' and global_type ~= 'string')
  or (ref_type ~= 'none' and ref_type ~= 'string') then
  return redis.error_reply('bad rate-limit key type')
end
local global_count = redis.call('INCR', KEYS[1])
if global_count == 1 then redis.call('EXPIRE', KEYS[1], 70) end
if global_count > tonumber(ARGV[1]) then return 0 end
local ref_count = redis.call('INCR', KEYS[2])
if ref_count == 1 then redis.call('EXPIRE', KEYS[2], 70) end
if ref_count > tonumber(ARGV[2]) then return 0 end
return 1
"""


async def allow_campaign_validation(ref_code, *, redis_factory=None, now=None):
    """Bound public validation globally and per partner without storing client identifiers."""
    code = _valid_ref_code(ref_code) or "invalid"
    current = now or datetime.now(timezone.utc)
    minute = int(current.timestamp()) // 60
    try:
        redis = await (redis_factory or get_redis)()
        allowed = await asyncio.wait_for(
            redis.eval(
                RATE_LIMIT_SCRIPT, 2,
                f"{PREFIX}:validation-rate:{minute}",
                f"{PREFIX}:validation-ref-rate:{code}:{minute}",
                MAX_VALIDATION_REQUESTS_PER_MINUTE,
                MAX_VALIDATION_REQUESTS_PER_REF_PER_MINUTE,
            ),
            TIMEOUT,
        )
        return bool(allowed)
    except Exception:
        # Fail closed: do not fall through to a Supabase lookup if Redis is down.
        return False


RECORD_SCRIPT = """
local seen_type = redis.call('TYPE', KEYS[1]).ok
local counter_type = redis.call('TYPE', KEYS[2]).ok
if seen_type ~= 'none' and seen_type ~= 'set' then return redis.error_reply('bad dedup type') end
if counter_type ~= 'none' and counter_type ~= 'hash' then return redis.error_reply('bad counter type') end
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then return 0 end
if redis.call('SCARD', KEYS[1]) >= tonumber(ARGV[5]) then return 0 end
redis.call('HINCRBY', KEYS[2], ARGV[2], 1)
redis.call('SADD', KEYS[1], ARGV[1])
redis.call('EXPIREAT', KEYS[1], ARGV[3])
redis.call('EXPIREAT', KEYS[2], ARGV[4])
return 1
"""


def normalize_campaign_source(value):
    source = str(value or "").strip().lower()
    return source if source in ALLOWED_SOURCES else ""


def _valid_ref_code(value):
    code = str(value or "").strip().upper()
    return code if re.fullmatch(r"[A-Z0-9_-]{3,32}", code) else ""


def _event_digest(value):
    try:
        event_id = str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return ""
    return hashlib.sha256(event_id.encode("ascii")).hexdigest()


async def _record(ref_code, source, event_digest, redis_factory, now):
    day = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    date = day.date().isoformat()
    redis = await redis_factory()
    return bool(await redis.eval(
        RECORD_SCRIPT, 2,
        f"{PREFIX}:seen:{ref_code}:{source}:{date}",
        f"{PREFIX}:day:{ref_code}:{date}",
        event_digest, source,
        int((day + timedelta(days=DEDUP_DAYS)).timestamp()),
        int((day + timedelta(days=COUNTER_DAYS)).timestamp()),
        MAX_EVENTS_PER_SOURCE_PER_DAY,
    ))


async def record_campaign_visit(ref_code, source, event_id, *, redis_factory=None, now=None):
    code = _valid_ref_code(ref_code)
    channel = normalize_campaign_source(source)
    digest = _event_digest(event_id)
    if not code or not channel or not digest:
        return False
    try:
        return await asyncio.wait_for(
            _record(code, channel, digest, redis_factory or get_redis, now or datetime.now(timezone.utc)),
            TIMEOUT,
        )
    except Exception:
        return False


async def _read(ref_code, redis_factory, now):
    day_now = now.astimezone(timezone.utc).date()
    start = day_now - timedelta(days=REPORT_DAYS - 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(REPORT_DAYS)]
    redis = await redis_factory()
    pipe = redis.pipeline(transaction=False)
    for date in days:
        pipe.hgetall(f"{PREFIX}:day:{ref_code}:{date}")
    rows = await pipe.execute()
    counts = dict.fromkeys(sorted(ALLOWED_SOURCES), 0)
    daily = []
    for date, row in zip(days, rows):
        day_counts = dict.fromkeys(sorted(ALLOWED_SOURCES), 0)
        for key, value in (row or {}).items():
            if key in day_counts:
                amount = int(value)
                if amount < 0:
                    raise ValueError("invalid campaign counter")
                day_counts[key] = amount
                counts[key] += amount
        daily.append({"date": date, "sources": day_counts, "total": sum(day_counts.values())})
    return {
        "ok": True, "kind": "partner_campaign_landing_sessions",
        "timezone": "UTC", "start": days[0], "end": days[-1],
        "total": sum(counts.values()), "sources": counts, "daily": daily,
        "unique_definition": "deduplicated random browser-session event; not unique people",
    }


async def read_campaign_visits(ref_code, *, redis_factory=None, now=None):
    code = _valid_ref_code(ref_code)
    if not code:
        raise ValueError("invalid partner ref code")
    return await asyncio.wait_for(
        _read(code, redis_factory or get_redis, now or datetime.now(timezone.utc)),
        TIMEOUT,
    )
