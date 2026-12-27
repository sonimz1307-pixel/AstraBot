"""Run the actual Gen worker loops on the isolated Render Redis with fixture handlers."""

import asyncio
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx


STAGING_SERVICES = {"srv-d8m6vjjsq97s73a41fhg", "srv-d8md6pjtqb8s73bugts0"}
TASK_IDS = {
    "web": "tsk_vid_01MAW0PY2F1671K48HAY8MDAXA",
    "telegram": "tsk_vid_01MAW1BGWCE2CCXFY3NFYSF5YW",
}


class ExistingResults(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        assert request.method == "GET" and request.url.host == "api.toapis.com"
        assert request.url.path.rsplit("/", 1)[-1] in TASK_IDS.values()
        return await super().handle_async_request(request)


def assert_isolation():
    assert os.environ.get("RENDER_SERVICE_ID") in STAGING_SERVICES
    assert urlsplit(os.environ["REDIS_URL"]).hostname == "red-d8mcur3bc2fs73dr2d4g"
    assert urlsplit(os.environ["SUPABASE_URL"]).hostname == "hdvxbqublximmgbmmybl.supabase.co"
    assert os.environ["REDIS_QUEUE_PREFIX"].startswith("nabex:stage:gen-cutover:")


async def run_worker():
    import seedance_standard_toapis as toapis
    import worker_gen
    from app.services import workspace_worker_jobs
    from queue_redis import get_redis

    redis = await get_redis()
    events = os.environ["REDIS_QUEUE_PREFIX"] + ":events"
    key = os.environ["TOAPIS_STANDARD_TRIAL_KEY"]
    toapis._client = lambda model: httpx.AsyncClient(
        headers={"Authorization": f"Bearer {key}"}, transport=ExistingResults(), timeout=15,
    )
    running = 0

    async def handle(job):
        nonlocal running
        running += 1
        job_id = job["job_id"]
        await redis.rpush(events, json.dumps(["start", job_id, running]))
        try:
            # Touch each page so the RSS experiment includes committed buffers.
            memory = bytearray(job.get("mib", 0) * 1024 * 1024)
            memory[::4096] = b"\1" * len(memory[::4096])
            if job.get("hold"):
                while not await redis.get(events + ":release"):
                    await asyncio.sleep(0.05)
            if job.get("existing"):
                task_id = await toapis.recorded_task(job_id)
                assert task_id == TASK_IDS[job["channel"]]
                result = await toapis.resume(task_id)
                assert urlsplit(result).hostname in toapis.MEDIA_HOSTS
            await asyncio.sleep(0.21)
            if memory:
                assert memory[0] == 1
            await redis.rpush(events, json.dumps(["finish", job_id, running]))
        finally:
            running -= 1

    async def no_recovery():
        return None

    worker_gen.handle_job = handle
    worker_gen.recover_seedance_deliveries = no_recovery
    workspace_worker_jobs.process_workspace_video_job = handle
    await worker_gen.run_generation_worker()


def rss_mib(pid):
    status = Path(f"/proc/{pid}/status").read_text()
    return int(next(line.split()[1] for line in status.splitlines() if line.startswith("VmRSS:"))) / 1024


async def run_probe():
    import seedance_standard_toapis as toapis
    from gen_queue_control import GenQueueControl
    from queue_redis import _reliable_stream_key, enqueue_reliable_job, get_redis

    redis = await get_redis()
    prefix = os.environ["REDIS_QUEUE_PREFIX"]
    control = GenQueueControl(redis, os.environ["GEN_QUEUE_NAME"])
    events = prefix + ":events"
    channels = {"web": toapis.WEB_QUEUE, "telegram": toapis.TELEGRAM_QUEUE}
    children, submission_keys = [], []

    async def history():
        return [json.loads(item) for item in await redis.lrange(events, 0, -1)]

    async def wait_for(check, timeout=45):
        async with asyncio.timeout(timeout):
            while not (result := await check()):
                await asyncio.sleep(0.05)
            return result

    async def send(name, channel=None, **options):
        job_id = f"{prefix.rsplit(':', 1)[-1]}-{name}"
        job = {"job_id": job_id, "channel": channel, **options}
        if channel:
            job["seedance_backend"] = await toapis.choose_backend("seedance_kie", toapis.STANDARD_MODEL)
        if job.get("seedance_backend") == "toapis":
            if options.get("existing"):
                state = f"nabex:seedance-toapis:submission:{job_id}"
                submission_keys.append(state)
                await redis.set(state, TASK_IDS[channel], ex=600)
            await enqueue_reliable_job(job, queue_name=channels[channel])
        else:
            await redis.rpush(control.queue_key, json.dumps(job))
        return job_id, job.get("seedance_backend", "kie")

    async def start():
        child = await asyncio.create_subprocess_exec(sys.executable, __file__, "worker")
        children.append(child)
        return child

    async def worker_ready():
        return (await control.status())["workers"]

    async def contains(event, ids):
        return set(ids) <= {job for phase, job, _ in await history() if phase == event}

    async def load(child, label, count, toapis_count):
        start_rss = rss_mib(child.pid)
        started = time.monotonic()
        ids = [(await send(f"{label}-gen-{i}", mib=6))[0] for i in range(count)]
        ids.extend([(await send(f"{label}-toapis-{i}", channel, mib=12))[0]
                    for i in range(toapis_count) for channel in channels])
        peak_rss = start_rss
        async with asyncio.timeout(45):
            while not await contains("finish", ids):
                peak_rss = max(peak_rss, rss_mib(child.pid))
                await asyncio.sleep(0.04)
        elapsed = time.monotonic() - started
        await asyncio.sleep(1)
        records = [entry for entry in await history() if entry[1] in ids]
        assert len([entry for entry in records if entry[0] == "finish"]) == len(ids)
        max_active = max(entry[2] for entry in records)
        assert max_active <= int(os.environ["GEN_WORKER_CONCURRENCY"])
        print(f"LOAD {label} jobs={len(ids)} max_active={max_active} rss_start={start_rss:.1f} "
              f"rss_peak={peak_rss:.1f} rss_after={rss_mib(child.pid):.1f} seconds={elapsed:.2f}", flush=True)

    try:
        assert await toapis._routing_backend() == "kie"
        first = await start()
        await wait_for(worker_ready)
        await load(first, "gen-only", 30, 0)
        assert await toapis._routing_backend("toapis") == "toapis"
        await load(first, "mixed", 30, 8)

        active_gen, _ = await send("active-gen", hold=True)
        active_web, backend = await send("active-web", "web", hold=True, existing=True)
        assert backend == "toapis"
        await wait_for(lambda: contains("start", [active_gen, active_web]))
        pause_id = await control.pause()
        held_web, _ = await send("held-web", "web", existing=True)
        held_tg, _ = await send("held-telegram", "telegram", existing=True)
        try:
            await control.wait(pause_id, 1, 0.6)
        except TimeoutError:
            pass
        else:
            raise AssertionError("Drain accepted while jobs were active")
        await redis.set(events + ":release", "1")
        drained = await control.wait(pause_id, 1, 20)
        assert await contains("finish", [active_gen, active_web])
        assert await redis.xlen(_reliable_stream_key(toapis.WEB_QUEUE)) == 1
        assert await redis.xlen(_reliable_stream_key(toapis.TELEGRAM_QUEUE)) == 1
        print("DRAIN_PASS active_completed=2 held_stream_jobs=2", flush=True)

        first.terminate()
        await first.wait()
        assert await toapis._routing_backend("kie") == "kie"
        new_web, web_route = await send("new-web", "web")
        new_tg, tg_route = await send("new-telegram", "telegram")
        assert web_route == tg_route == "kie"
        await start()

        async def restarted_paused():
            workers = await worker_ready()
            return any(k not in drained["workers"] and v["pause_id"] == pause_id for k, v in workers.items())

        await wait_for(restarted_paused)
        assert (await control.status())["queued"] == 2
        assert not any(phase == "start" and job in {held_web, held_tg, new_web, new_tg}
                       for phase, job, _ in await history())
        assert await control.resume(pause_id)
        await wait_for(lambda: contains("finish", [held_web, held_tg, new_web, new_tg]))

        async def streams_empty():
            for queue in channels.values():
                if await redis.xlen(_reliable_stream_key(queue)):
                    return False
            return True

        await wait_for(streams_empty)
        records = await history()
        for job_id in (active_gen, active_web, held_web, held_tg, new_web, new_tg):
            assert sum(phase == "finish" and job == job_id for phase, job, _ in records) == 1
        print("CUTOVER_PASS old_toapis_mp4=2 new_kie_routes=2 generations=0 balance_writes=0", flush=True)
    finally:
        for child in children:
            if child.returncode is None:
                child.terminate()
                await child.wait()
        keys = [key async for key in redis.scan_iter(match=prefix + ":*")]
        if keys or submission_keys:
            await redis.delete(*(keys + submission_keys))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        os.environ["REDIS_QUEUE_PREFIX"] = f"nabex:stage:gen-cutover:{uuid4().hex}"
        os.environ["GEN_QUEUE_NAME"] = "gen-qa"
        os.environ["GEN_WORKER_CONCURRENCY"] = "3"
        os.environ["TOAPIS_SEEDANCE_KEY"] = "fixture-handler-only"
    assert_isolation()
    asyncio.run(run_worker() if len(sys.argv) > 1 else run_probe())
