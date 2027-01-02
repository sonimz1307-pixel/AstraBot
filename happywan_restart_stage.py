"""Render staging only: restart the actual HappyWan Redis consumer after acceptance."""
import asyncio
import json
import os
import sys
from urllib.parse import urlsplit
from uuid import uuid4

PREFIX = "nabex:stage:happywan:restart:703f3ba"
WORKER = "srv-d8md6pjtqb8s73bugts0"
REDIS = "red-d8mcur3bc2fs73dr2d4g"
DATABASE = "hdvxbqublximmgbmmybl.supabase.co"
CHANNELS = ("site", "telegram")


def guard():
    if (os.getenv("RENDER_SERVICE_ID") != WORKER
            or urlsplit(os.environ["REDIS_URL"]).hostname != REDIS
            or urlsplit(os.environ["SUPABASE_URL"]).hostname != DATABASE
            or os.getenv("HAPPYWAN_STANDARD_BACKEND", "kie").lower() != "kie"):
        raise RuntimeError("Staging Redis, database, worker and default KIE route required")


def new_job(channel):
    job_id = uuid4().hex
    charge_ref = str(uuid4())
    return dict(job_id=job_id, kind="workspace_video_run" if channel == "site" else "tg_happywan_video_run",
                generation_id=str(uuid4()), user_id=4242, chat_id=4242, provider="happywan",
                model="happywan/video", mode="text_to_video", prompt="NABEX robot", duration=4,
                resolution="720P", aspect_ratio="16:9", enable_audio=False, happywan_backend="toapis",
                charge_tokens=8, charge_ref_id=charge_ref, happywan_charge={"ref_id":charge_ref, "amount":8},
                initial_submission=True, tier="standard")


async def child(phase):
    from unittest.mock import patch
    import httpx
    import happywan_worker as worker
    import happywan_billing as billing
    from app.services import workspace_worker_jobs as handlers
    from queue_redis import get_redis
    redis = await get_redis(worker.HAPPYWAN_QUEUE_NAME)
    scope = os.environ["HAPPYWAN_PROBE_METRICS"]
    jobs = json.loads(os.environ["HAPPYWAN_PROBE_JOBS"])
    by_id = {job["job_id"]: channel for channel, job in jobs.items()}
    media = "https://files2.toapis.xyz/stage-robot.mp4"

    async def provider(request):
        if request.url.host != "api.toapis.com":
            raise AssertionError("Unexpected provider")
        if request.method == "POST" and request.url.path == "/v1/videos/generations":
            body = json.loads(request.content)
            assert body["model"] == "happywan"
            job_id = body["client_business_id"]
            channel = by_id[job_id]
            count = await redis.hincrby(scope, channel + ":post", 1)
            assert count == 1 and phase == "before"
            return httpx.Response(200, json={"id":"tsk_vid_" + job_id})
        assert request.method == "GET"
        task = request.url.path.rsplit("/", 1)[-1]
        channel = by_id[task.removeprefix("tsk_vid_")]
        await redis.hset(scope, channel + ":" + phase, os.getpid())
        if phase == "before":
            await asyncio.Event().wait()
        return httpx.Response(200, json={"id":task, "status":"completed", "result":{"data":[{"url":media}]}})

    async def archive(**kwargs):
        assert kwargs["provider_video_url"] == media
        await redis.hincrby(scope, "site:delivery", 1)

    async def send(chat_id, url, **kwargs):
        assert chat_id == 4242 and url == media
        await redis.hincrby(scope, "telegram:delivery", 1)

    from contextlib import ExitStack
    real_client = httpx.AsyncClient

    def stub_client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(provider)
        return real_client(**kwargs)
    with ExitStack() as mocks:
        for obj, name, replacement in (
            (httpx,"AsyncClient",stub_client),
            (worker,"load_happywan_task_id",lambda *_: ""),
            (worker,"is_happywan_provider_submission_started",lambda *_: False),
            (worker,"persist_happywan_task_id",lambda *_: True),
            (billing,"mark_happywan_submission_started",lambda *a, **kw: True),
            (handlers.ww,"_update_workspace_generation",lambda *a, **kw: None),
            (handlers.ww,"_finalize_workspace_generation_from_url",archive),
            (handlers,"_tg_send_video_url",send),
        ):
            mocks.enter_context(patch.object(obj,name,replacement))
        await asyncio.gather(*(worker._happywan_worker_slot(i) for i in (1,2)))



async def run():
    guard()
    from redis.asyncio import Redis
    from happywan_transport import RedisHappyWanJournal
    from queue_redis import (
        enqueue_reliable_job, get_reliable_job_state, _reliable_group_name,
        _reliable_state_key, _reliable_stream_key, _QUEUE_PREFIX,
    )

    redis = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    commit = os.environ["RENDER_GIT_COMMIT"]
    lock = PREFIX + ":v2:started:" + commit
    if not await redis.set(lock, "1", nx=True, ex=86400):
        await redis.aclose()
        return

    queue = "stage-happywan-restart-" + uuid4().hex
    stream, group = _reliable_stream_key(queue), _reliable_group_name(queue)
    namespace = _QUEUE_PREFIX
    metrics = namespace + ":" + queue
    jobs = {channel: new_job(channel) for channel in CHANNELS}
    env = {k: os.environ[k] for k in ("PATH", "REDIS_URL", "SUPABASE_URL", "RENDER_SERVICE_ID", "REDIS_QUEUE_PREFIX")}
    env.update(
        REDIS_QUEUE_PREFIX=namespace, HAPPYWAN_PROBE_JOBS=json.dumps(jobs),
        HAPPYWAN_PROBE_METRICS=metrics, HAPPYWAN_QUEUE_NAME=queue,
        HAPPYWAN_STAGING_MODE="true",
        HAPPYWAN_STAGING_CONFIRMATION="I_CONFIRM_HAPPYWAN_STAGING_ONLY",
        HAPPYWAN_STAGING_SUPABASE_HOST=DATABASE, HAPPYWAN_STAGING_REDIS_HOST=REDIS,
        HAPPYWAN_GENERATION_ENABLED="true", HAPPYWAN_STANDARD_BACKEND="kie",
        HAPPYWAN_CONCURRENCY="2", HAPPYWAN_RELIABLE_STALE_SEC="120",
        TOAPIS_HAPPYWAN_KEY="fixture", PYTHONUNBUFFERED="1",
    )
    for name in ("REDIS_RELIABLE_STREAM_PREFIX", "REDIS_RELIABLE_GROUP_PREFIX", "REDIS_RELIABLE_STATE_PREFIX"):
        if name in os.environ:
            env[name] = os.environ[name]

    async def exercise(phase):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "happywan_restart_stage", phase, env=env)
        try:
            async with asyncio.timeout(50):
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError(f"Probe consumer exited in {phase} with status {proc.returncode}")
                    stats = await redis.hgetall(metrics)
                    states = {channel: await get_reliable_job_state(queue_name=queue, job_id=job["job_id"])
                              for channel, job in jobs.items()}
                    accepted = all(
                        states[channel].get("task_id") == "tsk_vid_" + job["job_id"]
                        and stats.get(channel + ":" + phase) for channel, job in jobs.items()
                    )
                    if accepted and (
                        phase == "before" or (
                            all(state.get("terminal") == "completed" for state in states.values())
                            and not await redis.xlen(stream)
                        )
                    ):
                        return stats
                    await asyncio.sleep(0.2)
        except TimeoutError as exc:
            raise RuntimeError(f"Probe timed out in {phase}: metrics={stats}, phases="
                               f"{[state.get('phase') for state in states.values()]}") from exc
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()

    try:
        for job in jobs.values():
            await enqueue_reliable_job(job, queue_name=queue)
        before = await exercise("before")
        if any(before.get(c + ":post") != "1" or before.get(c + ":delivery") for c in CHANNELS):
            raise AssertionError(f"Expected a single acceptance and no delivery before restart: {before}")

        # Reproduce lease expiry without waiting two minutes. The old process
        # is already stopped. Only the two entries in this test queue are aged.
        pending = await redis.xpending_range(stream, group, min="-", max="+", count=3)
        if len(pending) != len(CHANNELS):
            raise AssertionError(f"Expected {len(CHANNELS)} pending fixture entries, got {len(pending)}")
        for entry in pending:
            await redis.xclaim(stream, group, entry["consumer"], min_idle_time=0,
                               message_ids=[entry["message_id"]], idle=125000, justid=True)

        seen = await exercise("after")
        for c in CHANNELS:
            if seen.get(c + ":post") != "1" or seen.get(c + ":delivery") != "1":
                raise AssertionError(f"{c}: expected exactly one submission and delivery: {seen}")
            print(f"HAPPYWAN_RESTART_PASS channel={c} job={jobs[c]['job_id']} posts=1 delivery=1 "
                  f"worker={seen[c+':before']}->{seen[c+':after']} terminal=completed pending=0 route=kie",
                  flush=True)
    finally:
        journal = RedisHappyWanJournal(redis)
        await redis.delete(
            stream, metrics,
            *(_reliable_state_key(queue, job["job_id"]) for job in jobs.values()),
            *(journal._key(job["job_id"]) for job in jobs.values()),
        )
        await redis.aclose()


if __name__ == "__main__":
    guard()
    asyncio.run(child(sys.argv[1]))
