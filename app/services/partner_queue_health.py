"""Read-only partner queue startup diagnostics. Never log URLs, keys or event data."""
import asyncio
import hashlib
import re
import time


async def snapshot(client, stream, group, legacy, dead, dead_list):
    result = {}
    try:
        info = await client.info("server")
        version = str(info.get("redis_version", ""))
        if re.fullmatch(r"[0-9.]{1,24}", version):
            result["version"] = version
        result["started"] = int(time.time()) - int(info["uptime_in_seconds"])
        result["instance"] = hashlib.sha256(info["run_id"].encode()).hexdigest()[:16]
    except Exception as exc:
        result["info_error"] = type(exc).__name__
    for key, op, arg in [("legacy",client.llen,legacy), ("stream",client.xlen,stream),
                         ("dead_stream",client.xlen,dead), ("dead_list",client.llen,dead_list)]:
        try:
            result[key] = int(await op(arg))
        except Exception as exc:
            result[key] = type(exc).__name__
    groups = await client.xinfo_groups(stream)
    match = next((g for g in groups if g["name"] == group), None)
    if not match:
        result["group"] = "missing"
        return result
    result["pending"] = int(match["pending"])
    result["lag"] = int(match["lag"]) if match.get("lag") is not None else "unknown"
    consumers = await client.xinfo_consumers(stream, group)
    result["recent_30s"] = sum(0 <= int(c["idle"]) < 30000 for c in consumers)
    result["consumers"] = len(consumers)
    return result


async def report_once():
    try:
        from queue_redis import get_redis, _reliable_stream_key, _reliable_group_name, _queue_key
        from worker_chat import PARTNER_EVENTS_QUEUE_NAME as q, PARTNER_EVENTS_DEAD_LETTER_QUEUE_NAME as dead
        await asyncio.sleep(15)
        client = await get_redis(q)
        stats = await asyncio.wait_for(snapshot(
            client, _reliable_stream_key(q), _reliable_group_name(q), _queue_key(q),
            _reliable_stream_key(dead), _queue_key(dead)), timeout=10)
        print("[partner_health]", " ".join(f"{k}={v}" for k, v in stats.items()), flush=True)
    except Exception as exc:
        print("[partner_health] unavailable", type(exc).__name__, flush=True)
