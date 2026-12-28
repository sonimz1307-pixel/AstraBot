import asyncio
import json
import os
import re
import time
from typing import Any, Dict, Optional

from queue_intake_buffer import HELD_TARGET
from uuid import uuid4

from queue_redis import get_redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError


_QUEUE_PREFIX = os.getenv("REDIS_QUEUE_PREFIX", "astrabot:queue").strip().rstrip(":")
_DEFAULT_QUEUE_NAME = (os.getenv("TG_UPDATE_QUEUE_NAME", "tg_update") or "tg_update").strip()
_REDIS_RECONNECT_SLEEP_SEC = float(os.getenv("REDIS_RECONNECT_SLEEP_SEC", "2") or "2")
try:
    _TG_UPDATE_DEDUPE_TTL_SEC = int(os.getenv("TG_UPDATE_DEDUPE_TTL_SEC", "86400") or "86400")
except (TypeError, ValueError):
    _TG_UPDATE_DEDUPE_TTL_SEC = 86400
_TG_UPDATE_DEDUPE_TTL_SEC = max(60, min(7 * 24 * 3600, _TG_UPDATE_DEDUPE_TTL_SEC))


# Telegram payout accepts a card after stripping every non-digit character.
# Permanent DLQ redaction therefore must not assume only spaces/hyphens.
# This pattern catches 16-19 digits separated by arbitrary short non-digit
# chunks (dots, slashes, spaces, hyphens, etc.) without matching a slice of a
# longer all-digit number. The whole-string digit-count fallback below mirrors
# the payout parser exactly for the usual "card in one message" case.
_CARDLIKE_SEQUENCE_RE = re.compile(r"(?<!\d)(?:\d[^\d\r\n]{0,12}){15,18}\d(?!\d)")


def _redact_sensitive_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value

    # The payout handler does re.sub(r"\D", "", text), so any separator is
    # valid. If a string contains exactly one card-sized digit payload, redact
    # the entire string even when separators are unusual/long.
    digits = re.sub(r"\D", "", value)
    if 16 <= len(digits) <= 19:
        return "[REDACTED_CARD]"

    return _CARDLIKE_SEQUENCE_RE.sub("[REDACTED_CARD]", value)


def _redact_dead_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _redact_dead_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_dead_payload(v) for v in value]
    if isinstance(value, tuple):
        return [_redact_dead_payload(v) for v in value]
    return _redact_sensitive_text(value)


def _safe_queue_name(queue_name: Optional[str] = None) -> str:
    return (queue_name or _DEFAULT_QUEUE_NAME or "tg_update").strip() or "tg_update"


def _keys(queue_name: Optional[str] = None) -> Dict[str, str]:
    q = _safe_queue_name(queue_name)
    return {
        # Keep the ready-list key compatible with queue_redis naming style:
        # astrabot:queue:tg_update
        "ready": f"{_QUEUE_PREFIX}:{q}",
        "processing": f"{_QUEUE_PREFIX}:processing:{q}",
        "dead": f"{_QUEUE_PREFIX}:dead:{q}",
        "jobs": f"{_QUEUE_PREFIX}:jobs:{q}",
        "attempts": f"{_QUEUE_PREFIX}:attempts:{q}",
        "owners": f"{_QUEUE_PREFIX}:owners:{q}",
        "completed": f"{_QUEUE_PREFIX}:completed:{q}",
    }


def _completed_key(keys: Dict[str, str], job_id: str) -> str:
    return f"{keys['completed']}:{job_id}"


def _json_dumps(data: Dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def enqueue_tg_update_job(job: Dict[str, Any], queue_name: Optional[str] = None) -> str:
    """
    Reliable enqueue for Telegram updates.

    The ready list stores only job_id. The full payload is stored in a Redis hash.
    Duplicate update_ids are suppressed while ready/processing and for a bounded
    TTL after successful ACK or terminal dead-letter. A retry never overwrites
    the original payload for an already accepted job.
    """
    if not isinstance(job, dict):
        raise TypeError("job must be dict")

    job_id = str(job.get("job_id") or job.get("id") or "").strip()
    if not job_id:
        job_id = f"tg_update:{int(time.time() * 1000)}"
        job["job_id"] = job_id

    now_ts = time.time()
    job.setdefault("enqueued_ts", now_ts)
    job.setdefault("created_ts", now_ts)

    payload = _json_dumps(job)
    keys = _keys(queue_name)

    # The completed marker and active-job check are part of the same Lua
    # operation as enqueue, so a duplicate cannot race with a successful ACK.
    # An existing job keeps its original payload; a replay cannot replace it.
    script = HELD_TARGET + """
local jobs_key = KEYS[1]
local ready_key = KEYS[2]
local completed_key = KEYS[3]
local job_id = ARGV[1]
local payload = ARGV[2]
if redis.call('EXISTS', completed_key) == 1 then
    return 2
end
local exists = redis.call('HEXISTS', jobs_key, job_id)
if exists == 0 then
    redis.call('HSET', jobs_key, job_id, payload)
    redis.call('LPUSH', ingress_target(ready_key), job_id)
end
return exists
"""
    r = await get_redis()
    await r.eval(
        script,
        3,
        keys["jobs"],
        keys["ready"],
        _completed_key(keys, job_id),
        job_id,
        payload,
    )
    return job_id


async def dequeue_tg_update_job(
    *,
    timeout_sec: float = 5,
    queue_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Atomically move one job_id from ready -> processing and return its payload.

    This uses polling + Lua instead of BLPOP so that moving to processing and
    recording the processing timestamp happen as one Redis operation.
    """
    keys = _keys(queue_name)
    deadline = time.time() + max(0.0, float(timeout_sec or 0))

    script = """
local ready_key = KEYS[1]
local processing_key = KEYS[2]
local jobs_key = KEYS[3]
local attempts_key = KEYS[4]
local owners_key = KEYS[5]
local now_ts = ARGV[1]
local owner = ARGV[2]
local job_id = redis.call('RPOP', ready_key)
if not job_id then
    return nil
end
local payload = redis.call('HGET', jobs_key, job_id)
if not payload or redis.call('ZSCORE', processing_key, job_id) then
    return {job_id, '', '0'}
end
local attempt = redis.call('HINCRBY', attempts_key, job_id, 1)
redis.call('ZADD', processing_key, now_ts, job_id)
redis.call('HSET', owners_key, job_id, owner)
return {job_id, payload, tostring(attempt)}
"""

    while True:
        try:
            r = await get_redis()
            owner = uuid4().hex
            res = await r.eval(
                script,
                5,
                keys["ready"],
                keys["processing"],
                keys["jobs"],
                keys["attempts"],
                keys["owners"],
                time.time(),
                owner,
            )
        except (RedisTimeoutError, RedisConnectionError) as exc:
            print(f"[tg_update_queue] Redis dequeue error queue={keys['ready']}: {exc}", flush=True)
            await asyncio.sleep(_REDIS_RECONNECT_SLEEP_SEC)
            return None

        if res:
            job_id = str(res[0] or "")
            payload = str(res[1] or "")
            attempt = int(res[2] or 0)
            if not payload:
                # Orphan or duplicate ready entry: do not touch an active lease.
                continue
            try:
                job = json.loads(payload)
                if not isinstance(job, dict):
                    job = {"job_id": job_id, "raw": payload}
            except Exception:
                job = {"job_id": job_id, "raw": payload}
            job["_queue_job_id"] = job_id
            job["_attempt"] = attempt
            job["_lease_owner"] = owner
            return job

        if time.time() >= deadline:
            return None
        await asyncio.sleep(0.25)


async def ack_tg_update_job(
    job_id: str,
    queue_name: Optional[str] = None,
    *,
    lease_owner: str,
) -> bool:
    """ACK only the currently owned processing lease."""
    if not job_id or not lease_owner:
        return False
    keys = _keys(queue_name)
    script = """
if redis.call('HGET', KEYS[5], ARGV[1]) ~= ARGV[3]
   or not redis.call('ZSCORE', KEYS[1], ARGV[1]) then
    return 0
end
if redis.call('HEXISTS', KEYS[2], ARGV[1]) == 1 then
    redis.call('SET', KEYS[4], '1', 'EX', ARGV[2])
end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('HDEL', KEYS[3], ARGV[1])
redis.call('HDEL', KEYS[5], ARGV[1])
return 1
"""
    r = await get_redis()
    return bool(await r.eval(
        script, 5, keys["processing"], keys["jobs"], keys["attempts"],
        _completed_key(keys, job_id), keys["owners"],
        job_id, _TG_UPDATE_DEDUPE_TTL_SEC, lease_owner,
    ))


async def heartbeat_tg_update_job(
    job_id: str,
    queue_name: Optional[str] = None,
    *,
    lease_owner: str,
) -> bool:
    """Refresh only the caller's current lease."""
    if not job_id or not lease_owner:
        return False
    keys = _keys(queue_name)
    script = """
if redis.call('HGET', KEYS[2], ARGV[1]) == ARGV[3]
   and redis.call('ZSCORE', KEYS[1], ARGV[1]) then
    redis.call('ZADD', KEYS[1], ARGV[2], ARGV[1])
    return 1
end
return 0
"""
    r = await get_redis()
    return bool(await r.eval(
        script, 2, keys["processing"], keys["owners"], job_id, time.time(), lease_owner,
    ))


async def fail_tg_update_job(
    job: Dict[str, Any],
    *,
    error: str = "",
    max_attempts: int = 3,
    queue_name: Optional[str] = None,
) -> str:
    """Retry or dead-letter the owned lease; return lost_lease if ownership changed."""
    job_id = str(job.get("_queue_job_id") or job.get("job_id") or "").strip()
    owner = str(job.get("_lease_owner") or "")
    if not job_id or not owner:
        return "lost_lease"

    keys = _keys(queue_name)
    r = await get_redis()
    attempt = int(job.get("_attempt") or 1)
    terminal = attempt >= max(1, int(max_attempts or 3))
    payload_raw = ""
    dead_json = ""
    if terminal:
        payload_raw = await r.hget(keys["jobs"], job_id) or ""
        try:
            dead_payload = json.loads(payload_raw or "{}")
            if not isinstance(dead_payload, dict):
                dead_payload = {"raw": payload_raw}
        except Exception:
            dead_payload = {"raw": payload_raw}
        dead_payload["job_id"] = job_id
        dead_payload["dead_ts"] = time.time()
        dead_payload["attempts"] = attempt
        dead_payload["last_error"] = (error or "")[-2000:]
        dead_json = _json_dumps(_redact_dead_payload(dead_payload))

    script = """
local id = ARGV[1]
if redis.call('HGET', KEYS[7], id) ~= ARGV[2]
   or not redis.call('ZSCORE', KEYS[1], id) then
    return 0
end
local payload = redis.call('HGET', KEYS[2], id)
if not payload then
    return 0
end
if ARGV[3] == '1' then
    if payload ~= ARGV[4] then
        return 0
    end
    redis.call('RPUSH', KEYS[5], ARGV[5])
    redis.call('SET', KEYS[6], '1', 'EX', ARGV[6])
    redis.call('HDEL', KEYS[2], id)
    redis.call('HDEL', KEYS[3], id)
else
    redis.call('LPUSH', KEYS[4], id)
end
redis.call('ZREM', KEYS[1], id)
redis.call('HDEL', KEYS[7], id)
return 1
"""
    changed = await r.eval(
        script, 7, keys["processing"], keys["jobs"], keys["attempts"],
        keys["ready"], keys["dead"], _completed_key(keys, job_id), keys["owners"],
        job_id, owner, "1" if terminal else "0", payload_raw, dead_json,
        _TG_UPDATE_DEDUPE_TTL_SEC,
    )
    if not changed:
        return "lost_lease"
    return "dead" if terminal else "retry"


async def requeue_stale_tg_updates(
    *,
    stale_after_sec: float = 1800,
    max_attempts: int = 3,
    queue_name: Optional[str] = None,
    limit: int = 25,
) -> Dict[str, int]:
    """
    Requeue processing jobs whose heartbeat stopped.

    If the attempt limit is already reached, move the update to dead-letter.
    """
    keys = _keys(queue_name)
    cutoff = time.time() - max(1.0, float(stale_after_sec or 1800))
    batch_limit = max(1, int(limit or 25))
    r = await get_redis()
    job_ids = await r.zrangebyscore(keys["processing"], "-inf", cutoff, start=0, num=batch_limit)
    requeued = 0
    dead = 0

    # Recheck the lease and attempt inside the same Redis operation that
    # moves the job. A worker heartbeat or another recovery may have run
    # after ZRANGEBYSCORE, and no crash may leave a job between queues.
    script = """
local score = redis.call('ZSCORE', KEYS[1], ARGV[1])
if not score or tonumber(score) > tonumber(ARGV[2]) then
    return 0
end
local attempt = redis.call('HGET', KEYS[3], ARGV[1]) or '1'
if attempt ~= ARGV[3] then
    return 0
end
local payload = redis.call('HGET', KEYS[2], ARGV[1])
if not payload then
    redis.call('ZREM', KEYS[1], ARGV[1])
    redis.call('HDEL', KEYS[3], ARGV[1])
    redis.call('HDEL', KEYS[7], ARGV[1])
    return 3
end
if ARGV[4] == '1' then
    if payload ~= ARGV[5] then
        return 0
    end
    redis.call('RPUSH', KEYS[5], ARGV[6])
    redis.call('SET', KEYS[6], '1', 'EX', ARGV[7])
    redis.call('HDEL', KEYS[2], ARGV[1])
    redis.call('HDEL', KEYS[3], ARGV[1])
    redis.call('ZREM', KEYS[1], ARGV[1])
    redis.call('HDEL', KEYS[7], ARGV[1])
    return 2
end
redis.call('LPUSH', KEYS[4], ARGV[1])
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[7], ARGV[1])
return 1
"""

    for job_id in job_ids or []:
        job_id = str(job_id)
        attempt_raw = await r.hget(keys["attempts"], job_id)
        expected_attempt = str(attempt_raw if attempt_raw is not None else "1")
        try:
            attempt = int(expected_attempt)
        except (TypeError, ValueError):
            attempt = 1

        terminal = attempt >= max(1, int(max_attempts or 3))
        payload_raw = ""
        dead_json = ""
        if terminal:
            payload_raw = await r.hget(keys["jobs"], job_id) or ""
            try:
                dead_payload = json.loads(payload_raw or "{}")
                if not isinstance(dead_payload, dict):
                    dead_payload = {"raw": payload_raw}
            except Exception:
                dead_payload = {"raw": payload_raw}
            dead_payload["job_id"] = job_id
            dead_payload["dead_ts"] = time.time()
            dead_payload["attempts"] = attempt
            dead_payload["last_error"] = "processing timeout / worker died"
            dead_json = _json_dumps(_redact_dead_payload(dead_payload))

        result = await r.eval(
            script,
            7,
            keys["processing"],
            keys["jobs"],
            keys["attempts"],
            keys["ready"],
            keys["dead"],
            _completed_key(keys, job_id),
            keys["owners"],
            job_id,
            cutoff,
            expected_attempt,
            "1" if terminal else "0",
            payload_raw,
            dead_json,
            _TG_UPDATE_DEDUPE_TTL_SEC,
        )
        if result == 1:
            requeued += 1
        elif result == 2:
            dead += 1

    return {"requeued": requeued, "dead": dead}


async def get_tg_update_queue_stats(queue_name: Optional[str] = None) -> Dict[str, Any]:
    keys = _keys(queue_name)
    r = await get_redis()
    ready, processing, dead, jobs = await asyncio.gather(
        r.llen(keys["ready"]),
        r.zcard(keys["processing"]),
        r.llen(keys["dead"]),
        r.hlen(keys["jobs"]),
    )
    return {
        "ok": True,
        "queue_name": _safe_queue_name(queue_name),
        "ready_key": keys["ready"],
        "processing_key": keys["processing"],
        "dead_key": keys["dead"],
        "ready": int(ready or 0),
        "processing": int(processing or 0),
        "dead": int(dead or 0),
        "stored_jobs": int(jobs or 0),
    }
