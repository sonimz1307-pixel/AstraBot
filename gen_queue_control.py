import argparse
import asyncio
import json
import os
from dataclasses import dataclass
from uuid import uuid4

from queue_redis import _queue_key, get_redis


_POP_IF_RUNNING = """
local pause = redis.call('GET', KEYS[1])
if pause then return {pause, false} end
return {false, redis.call('LPOP', KEYS[2])}
"""

_RESUME = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass
class WorkerActivity:
    pause_id: str | None = None
    active_jobs: int = 0
    recovery_active: bool = False


class GenQueueControl:
    def __init__(self, redis, queue_name):
        self.redis = redis
        self.queue_key = _queue_key(queue_name)
        self.pause_key = f"{self.queue_key}:control:pause"
        self.status_prefix = f"{self.queue_key}:control:worker:"

    async def pause(self):
        while True:
            pause_id = uuid4().hex
            if await self.redis.set(self.pause_key, pause_id, nx=True):
                return pause_id
            existing = await self.redis.get(self.pause_key)
            if existing:
                return existing

    async def resume(self, pause_id):
        return bool(await self.redis.eval(_RESUME, 1, self.pause_key, pause_id))

    async def pop(self):
        pause_id, payload = await self.redis.eval(_POP_IF_RUNNING, 2, self.pause_key, self.queue_key)
        if payload is None:
            return pause_id, None
        try:
            return pause_id, json.loads(payload)
        except (ValueError, TypeError):
            return pause_id, {"job_id": "bad_payload", "raw": payload}

    async def recovery_paused(self):
        return bool(await self.redis.get(self.pause_key))

    async def publish(self, worker_id, activity):
        await self.redis.set(
            f"{self.status_prefix}{worker_id}",
            json.dumps(vars(activity)),
            ex=15,
        )

    async def status(self):
        keys = {key async for key in self.redis.scan_iter(match=f"{self.status_prefix}*")}
        # Read the gate, list depth, and discovered heartbeats at one point in time.
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.get(self.pause_key)
            pipe.llen(self.queue_key)
            for key in sorted(keys):
                pipe.get(key)
            pause_id, queued, *heartbeats = await pipe.execute()
        workers = {}
        for key, raw in zip(sorted(keys), heartbeats):
            if raw is not None:
                workers[key.removeprefix(self.status_prefix)] = json.loads(raw)
        return {"pause_id": pause_id, "queued": queued, "workers": workers}

    async def wait(self, pause_id, expected_workers, timeout, *, require_empty=False):
        deadline = asyncio.get_running_loop().time() + timeout
        async with asyncio.timeout_at(deadline):
            while True:
                state = await self.status()
                if state["pause_id"] != pause_id:
                    raise RuntimeError("This pause is no longer active")
                workers = state["workers"].values()
                if len(workers) == expected_workers and all(
                    worker["pause_id"] == pause_id
                    and worker["active_jobs"] == 0
                    and not worker["recovery_active"]
                    for worker in workers
                ) and (not require_empty or state["queued"] == 0):
                    return state
                await asyncio.sleep(1)


async def _run_command(args):
    queue_name = (os.getenv("GEN_QUEUE_NAME", "gen") or "gen").strip() or "gen"
    redis = await get_redis(queue_name=queue_name)
    control = GenQueueControl(redis, queue_name)
    if args.command == "pause":
        result = {"pause_id": await control.pause()}
    elif args.command == "resume":
        if not await control.resume(args.pause_id):
            raise RuntimeError("This pause is no longer active")
        result = {"resumed": True}
    elif args.command == "wait":
        result = await control.wait(
            args.pause_id, args.expect_workers, args.timeout, require_empty=args.require_empty,
        )
    else:
        result = await control.status()
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Pause, inspect, or resume the Gen worker queue")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pause")
    commands.add_parser("status")
    resume = commands.add_parser("resume")
    resume.add_argument("pause_id")
    wait = commands.add_parser("wait")
    wait.add_argument("pause_id")
    wait.add_argument("--expect-workers", required=True, type=int)
    wait.add_argument("--timeout", required=True, type=float)
    wait.add_argument("--require-empty", action="store_true")
    args = parser.parse_args()
    if args.command == "wait" and not (args.expect_workers > 0 and 0 < args.timeout < float("inf")):
        parser.error("expected worker count and timeout must be positive and finite")
    try:
        asyncio.run(_run_command(args))
    except TimeoutError:
        parser.exit(1, "Timed out waiting for Gen workers; the pause remains active.\n")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
