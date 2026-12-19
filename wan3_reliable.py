from __future__ import annotations

import os
from typing import Optional

from queue_redis import _reliable_stream_key, get_redis


REDIS_RELIABLE_STATE_PREFIX = (os.getenv("REDIS_RELIABLE_STATE_PREFIX", "astrabot:jobstate") or "astrabot:jobstate").strip().rstrip(":") or "astrabot:jobstate"
WAN3_POST_START_DEDUPE_TTL_SEC = max(86400, int(os.getenv("WAN3_POST_START_DEDUPE_TTL_SEC", "259200") or "259200"))


def wan3_reliable_dedupe_key(queue_name: str, job_id: str) -> str:
    q = str(queue_name or "wan3").strip() or "wan3"
    jid = str(job_id or "").strip()
    if not jid:
        raise ValueError("Wan 3.0 job_id is required")
    return f"{REDIS_RELIABLE_STATE_PREFIX}:dedupe:{q}:{jid}"


async def wan3_reliable_enqueue_known(*, queue_name: str, job_id: str, make_durable: bool = True) -> Optional[bool]:
    """True for a live matching job, False for no receipt, None if uncertain.

    Keep ambiguous receipts durable during reconciliation. Letting them expire
    could turn an unresolved delivery into an apparent orphan on the next scan.
    """
    queue = str(queue_name or "").strip() or "wan3"
    key = wan3_reliable_dedupe_key(queue, job_id)
    script = """
local receipt = redis.call('GET', KEYS[1])
if not receipt then return 0 end
if ARGV[2] == '1' then redis.call('PERSIST', KEYS[1]) end
if not string.match(receipt, '^[0-9]+%-[0-9]+$') then return -1 end
local entries = redis.call('XRANGE', KEYS[2], receipt, receipt, 'COUNT', 1)
if #entries == 0 then return -1 end
local fields = entries[1][2]
for i = 1, #fields, 2 do
    if fields[i] == 'job_id' and fields[i+1] == ARGV[1] then return 1 end
end
return -1
"""
    try:
        redis = await get_redis(queue)
        result = await redis.eval(
            script, 2, key, _reliable_stream_key(queue),
            str(job_id).strip(), int(make_durable),
        )
        if result == -1:
            print(f"[wan3] enqueue receipt unverifiable queue={queue} job={job_id}", flush=True)
        return {0: False, 1: True}.get(result)
    except Exception:
        return None


async def wan3_release_enqueue_marker(*, queue_name: str, job_id: str) -> bool:
    """Restore bounded dedupe retention after provider start/terminal settlement.

    Do not refresh an already bounded TTL. That makes this safe to call from the
    reconciler as cleanup for a previous transient Redis failure without keeping
    successful-job dedupe keys alive forever.
    """
    key = wan3_reliable_dedupe_key(queue_name, job_id)
    redis = await get_redis(queue_name)
    ttl = int(await redis.ttl(key))
    if ttl == -2:
        return False
    if ttl == -1:
        await redis.expire(key, WAN3_POST_START_DEDUPE_TTL_SEC)
    return True
