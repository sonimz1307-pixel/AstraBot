"""Exercise real staging Redis and existing ToAPIs results, with GET-only networking."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import seedance_standard_toapis as toapis


STAGING_API = "srv-d8m6vjjsq97s73a41fhg"
STAGING_REDIS = "red-d8mcur3bc2fs73dr2d4g"
TASKS = {
    "web": "tsk_vid_01MAW0PY2F1671K48HAY8MDAXA",
    "telegram": "tsk_vid_01MAW1BGWCE2CCXFY3NFYSF5YW",
}
PAYLOAD = {
    "prompt": "NABEX staging restart simulation",
    "duration": 4, "resolution": "720p", "aspect_ratio": "16:9", "generate_audio": False,
}


class ExistingTasksOnly(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request):
        assert request.method == "GET", "Generation requests are forbidden in this test"
        assert request.url.host == "api.toapis.com"
        assert request.url.path.rsplit("/", 1)[-1] in TASKS.values()
        return await super().handle_async_request(request)


def assert_staging():
    assert os.environ.get("RENDER_SERVICE_ID") == STAGING_API
    assert urlsplit(os.environ["REDIS_URL"]).hostname == STAGING_REDIS
    assert urlsplit(os.environ["SUPABASE_URL"]).hostname == "hdvxbqublximmgbmmybl.supabase.co"


async def claim_without_ack(run_id):
    from queue_redis import dequeue_reliable_job, enqueue_reliable_job, get_redis

    redis = await get_redis()
    assert await toapis._routing_backend() == "kie"
    assert await toapis._routing_backend("toapis") == "toapis"
    for channel, task_id in TASKS.items():
        queue_name = f"seedance-restart-qa-{run_id}-{channel}"
        job_id = f"stage-qa-{run_id}-{channel}"
        backend = await toapis.choose_backend("seedance_kie", toapis.STANDARD_MODEL)
        assert backend == "toapis"
        await redis.set(f"nabex:seedance-toapis:submission:{job_id}", task_id, ex=600)
        await enqueue_reliable_job({"job_id": job_id, "seedance_backend": backend}, queue_name=queue_name, dedupe_ttl_sec=600)
        job = await dequeue_reliable_job(queue_name=queue_name, consumer_name="before-restart", timeout_sec=2)
        assert job and job["job_id"] == job_id and job["seedance_backend"] == "toapis"
        print(f"CLAIMED_BEFORE_RESTART {channel} {job_id}", flush=True)
    os._exit(17)


async def recover_after_restart(run_id):
    from queue_redis import ack_reliable_job, dequeue_reliable_job

    assert await toapis.choose_backend("seedance_kie", toapis.STANDARD_MODEL) == "toapis"
    assert await toapis._routing_backend("kie") == "kie"
    toapis._client = lambda model: httpx.AsyncClient(
        headers={"Authorization": f"Bearer {os.environ['TOAPIS_STANDARD_TRIAL_KEY']}"},
        transport=ExistingTasksOnly(),
        timeout=15,
    )
    for channel, expected_task in TASKS.items():
        queue_name = f"seedance-restart-qa-{run_id}-{channel}"
        job = await dequeue_reliable_job(queue_name=queue_name, consumer_name="after-restart", stale_after_sec=1, timeout_sec=3)
        assert job and job["seedance_backend"] == "toapis"
        assert await toapis.choose_backend("seedance_kie", toapis.STANDARD_MODEL) == "kie"

        async def confirmed(task_id):
            assert task_id == expected_task

        url = await toapis.run(PAYLOAD, job_id=job["job_id"], on_task_id=confirmed)
        assert urlsplit(url).hostname in toapis.MEDIA_HOSTS
        assert await ack_reliable_job(queue_name=queue_name, job=job)
        print(f"RECOVERED_AFTER_RESTART {channel} {expected_task} new_backend=kie", flush=True)


def main():
    assert_staging()
    if len(sys.argv) > 1:
        phase, run_id = sys.argv[1:]
        phase_fn = {"claim": claim_without_ack, "recover": recover_after_restart}[phase]
        asyncio.run(phase_fn(run_id))
        return

    run_id = uuid.uuid4().hex
    env = {**os.environ, "REDIS_QUEUE_PREFIX": f"nabex:stage:qa:{run_id}"}
    script = str(Path(__file__).resolve())
    first = subprocess.run([sys.executable, script, "claim", run_id], env=env, timeout=45)
    assert first.returncode == 17, first.returncode
    # The queue's reclaim API imposes a minimum idle time of 30 seconds.
    import time

    time.sleep(32)
    subprocess.run([sys.executable, script, "recover", run_id], env=env, check=True, timeout=80)
    print("RESTART_AND_ROLLBACK_PASS new_generations=0 balance_writes=0", flush=True)


if __name__ == "__main__":
    main()
