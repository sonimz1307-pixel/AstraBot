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
    with ExitStack() as mocks:
        for obj, name, replacement in (
            (httpx,"AsyncClient",lambda **kw: real_client(transport=httpx.MockTransport(provider), **kw)),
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
    from queue_redis import enqueue_reliable_job, get_reliable_job_state, _reliable_stream_key, _QUEUE_PREFIX
    redis = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    commit = os.environ["RENDER_GIT_COMMIT"]
    # One probe per staging release. Its process and stream cannot see other jobs.
    if not await redis.set(PREFIX + ":started:" + commit, "1", nx=True, ex=86400):
        await redis.aclose()
        return
    # Resume the two specific fixtures left pending by the initial probe deadline.
    queue = "stage-happywan-restart-965f9dcb25dc452a850372a0e3351b72"
    stream = _reliable_stream_key(queue)
    # Match the parent's actual Redis stream namespace in both child processes.
    namespace = _QUEUE_PREFIX
    metrics = namespace + ":" + queue
    seen = await redis.hgetall(metrics)
    if all(seen.get(c+":delivery") == "1" for c in CHANNELS) and not await redis.xlen(stream):
        await redis.aclose()
        return
    jobs = {}
    for _, fields in await redis.xrange(stream, count=3):
        job = json.loads(fields["payload"])
        channel = {"workspace_video_run":"site","tg_happywan_video_run":"telegram"}[job["kind"]]
        assert channel not in jobs and job["happywan_backend"] == "toapis"
        assert job["user_id"] == 4242 and job["prompt"] == "NABEX robot"
        state = await get_reliable_job_state(queue_name=queue,job_id=job["job_id"])
        assert state["task_id"] == "tsk_vid_" + job["job_id"]
        assert seen[channel+":post"] == "1" and seen[channel+":before"]
        jobs[channel] = job
    assert set(jobs) == set(CHANNELS)
    env = {k:os.environ[k] for k in ("PATH","REDIS_URL","SUPABASE_URL","RENDER_SERVICE_ID","REDIS_QUEUE_PREFIX")}
    env.update(REDIS_QUEUE_PREFIX=namespace, HAPPYWAN_PROBE_JOBS=json.dumps(jobs), HAPPYWAN_PROBE_METRICS=metrics,
               HAPPYWAN_QUEUE_NAME=queue, HAPPYWAN_STAGING_MODE="true",
               HAPPYWAN_STAGING_CONFIRMATION="I_CONFIRM_HAPPYWAN_STAGING_ONLY",
               HAPPYWAN_STAGING_SUPABASE_HOST=DATABASE,HAPPYWAN_STAGING_REDIS_HOST=REDIS,
               HAPPYWAN_GENERATION_ENABLED="true", HAPPYWAN_STANDARD_BACKEND="kie",
               HAPPYWAN_CONCURRENCY="2", HAPPYWAN_RELIABLE_STALE_SEC="120",
               TOAPIS_HAPPYWAN_KEY="fixture", PYTHONUNBUFFERED="1")
    for phase in ("after",):
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "happywan_restart_stage", phase, env=env)
        try:
            async with asyncio.timeout(420):
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError("Probe consumer exited early")
                    states = [await get_reliable_job_state(queue_name=queue,job_id=j["job_id"]) for j in jobs.values()]
                    seen = await redis.hgetall(metrics)
                    if all(s.get("task_id") == "tsk_vid_" + j["job_id"] and seen.get(c+":"+phase)
                           for s,(c,j) in zip(states,jobs.items())):
                        if phase == "before" or (all(s.get("terminal") == "completed" for s in states)
                                                 and not await redis.xlen(_reliable_stream_key(queue))):
                            break
                    await asyncio.sleep(1)
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
    for c in CHANNELS:
        assert seen[c+":post"] == seen[c+":delivery"] == "1"
        # Linux PID namespaces may reuse a PID across Render instances.
        print(f"HAPPYWAN_RESTART_PASS channel={c} job={jobs[c]['job_id']} posts=1 delivery=1 "
              f"worker={seen[c+':before']}->{seen[c+':after']} terminal=completed pending=0 route=kie",flush=True)
    await redis.expire(metrics,86400)
    await redis.aclose()


if __name__ == "__main__":
    guard()
    asyncio.run(child(sys.argv[1]))
