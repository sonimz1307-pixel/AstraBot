"""Redis ingress hold for maintenance. Existing consumers keep their original keys."""
from uuid import uuid4

# The write target and submission bookkeeping must be chosen in the same Lua call.
HELD_TARGET = """
local function ingress_target(key)
    if redis.call('EXISTS', key .. ':intake-pause') == 1 then
        return key .. ':intake-held'
    end
    return key
end
"""

_RELEASE = """
local key = KEYS[1]
local pause = key .. ':intake-pause'
local held = key .. ':intake-held'
if redis.call('GET', pause) ~= ARGV[1] then
    return -1
end
local count = 0
local remaining
if ARGV[2] == 'stream' then
    local batch = redis.call('XRANGE', held, '-', '+', 'COUNT', 100)
    for _, entry in ipairs(batch) do
        redis.call('XADD', key, '*', unpack(entry[2]))
        redis.call('XDEL', held, entry[1])
        count = count + 1
    end
    remaining = redis.call('XLEN', held)
else
    local pop = ARGV[2] == 'telegram' and 'RPOP' or 'LPOP'
    local push = ARGV[2] == 'telegram' and 'LPUSH' or 'RPUSH'
    for i = 1, 100 do
        local entry = redis.call(pop, held)
        if not entry then break end
        redis.call(push, key, entry)
        count = count + 1
    end
    remaining = redis.call('LLEN', held)
end
if remaining == 0 then
    redis.call('DEL', held, pause)
    return 0
end
return count
"""


async def pause_ingress(redis, key, kind):
    if kind not in {"telegram", "list", "stream"}:
        raise ValueError("Unknown queue type")
    ticket = f"{kind}:{uuid4().hex}"
    if not await redis.set(f"{key}:intake-pause", ticket, nx=True):
        raise RuntimeError("An ingress pause already exists")
    return ticket


async def resume_ingress(redis, key, ticket):
    kind = ticket.partition(":")[0]
    if kind not in {"telegram", "list", "stream"}:
        raise ValueError("Invalid pause ticket")
    while True:
        remaining = await redis.eval(_RELEASE, 1, key, ticket, kind)
        if remaining < 0:
            raise RuntimeError("Pause ticket is not active")
        if remaining == 0:
            return


def main():
    import argparse
    import asyncio

    from queue_redis import _queue_key, _reliable_stream_key, get_redis
    from tg_update_queue import _keys

    parser = argparse.ArgumentParser(description="Hold or release new writes to an individual queue")
    parser.add_argument("action", choices=("pause", "resume", "status"))
    parser.add_argument("kind", choices=("telegram", "list", "stream"))
    parser.add_argument("queue")
    parser.add_argument("--ticket")
    options = parser.parse_args()
    if options.action == "resume" and not (options.ticket or "").startswith(options.kind + ":"):
        parser.error("resume requires the matching pause ticket")

    async def run():
        if options.kind == "telegram":
            key = _keys(options.queue)["ready"]
            redis = await get_redis()
        elif options.kind == "stream":
            key = _reliable_stream_key(options.queue)
            redis = await get_redis(options.queue)
        else:
            key = _queue_key(options.queue)
            redis = await get_redis()
        if options.action == "pause":
            print(await pause_ingress(redis, key, options.kind))
        elif options.action == "resume":
            await resume_ingress(redis, key, options.ticket)
        else:
            size = redis.xlen if options.kind == "stream" else redis.llen
            print({
                "pause": await redis.get(key + ":intake-pause"),
                "ready_entries": await size(key),
                "held_entries": await size(key + ":intake-held"),
            })

    asyncio.run(run())


if __name__ == "__main__":
    main()
