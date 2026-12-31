"""Run the Kling 3.0 New restart fixture in a separate Render staging process."""
import asyncio
import json
import os
import sys
from urllib.parse import urlsplit
from uuid import uuid4

from happywan_restart_stage import guard


async def child(url, scope, phase):
    from unittest.mock import patch

    import httpx
    from redis.asyncio import Redis

    import kling3_kie_flow as flow
    from kling3_kie_recovery import Kling3Recovery

    redis = Redis.from_url(url, decode_responses=True)
    recovery = Kling3Recovery(redis, scope, "https://fixture.invalid/callback")
    real_client = httpx.AsyncClient

    async def provider(request):
        assert request.url.host == "kie.invalid"
        if request.url.path == flow.CREATE_PATH:
            body = json.loads(request.content)
            assert body["model"] == "kling-3.0/video"
            assert await redis.hincrby(scope, "creates", 1) == 1
            await redis.hset(scope, "callback_url", body["callBackUrl"])
            if phase == "crash":
                os._exit(73)
            raise httpx.ReadTimeout("Fixture accepted the task", request=request)
        assert request.url.path == flow.STATUS_PATH
        assert request.url.params["taskId"] == "fixture-task"
        return httpx.Response(200, json={"code": 200, "data": {
            "taskId": "fixture-task", "state": "success",
            "resultJson": json.dumps({"resultUrls": ["https://fixture.invalid/video.mp4"]}),
        }})

    try:
        with (
            patch.object(flow, "KIE_API_BASE", "https://kie.invalid"),
            patch.object(flow, "KIE_API_TOKEN", "fixture"),
            patch.object(httpx, "AsyncClient", lambda **kw: real_client(
                transport=httpx.MockTransport(provider), **kw
            )),
        ):
            if phase in {"crash", "timeout"}:
                assert await recovery.register("job", {"prompt": "Blue cup"})
                assert await redis.hsetnx(scope, "debit", "-9")
                assert await recovery.submit("job") is None
                assert await recovery.reconcile("job") is None
            else:
                assert not await recovery.register("job", {"prompt": "Blue cup"})
                assert await recovery.submit("job") is None
                assert await recovery.reconcile("job") is None
                token = (await redis.hget(scope, "callback_url")).rsplit("/", 1)[1]
                payload = {"data": {"taskId": "fixture-task"}}
                await recovery.callback("job", token, payload)
                first = await recovery.reconcile("job")
                await recovery.callback("job", token, payload)
                assert first == await recovery.reconcile("job")
                assert first["status"] == "succeeded"
                assert await recovery.submit("job") == "fixture-task"
                assert await redis.hget(scope, "creates") == "1"
                assert await redis.hget(scope, "debit") == "-9"
                assert not await redis.hexists(scope, "refund")
                print("KLING3_NEW_STAGE_RECOVERY_OK creates=1 fixture_debits=1 refunds=0", flush=True)
    finally:
        await redis.aclose()


async def run():
    guard()
    from redis.asyncio import Redis

    url = os.environ["REDIS_URL"]
    redis = Redis.from_url(url)
    try:
        for phase, exit_code in (("crash", 73), ("timeout", 0)):
            scope = f"nabex:stage:kling3-new:restart:{uuid4().hex}"
            try:
                for step, expected in ((phase, exit_code), ("resume", 0)):
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "kling3_new_restart_stage", scope, step
                    )
                    try:
                        status = await asyncio.wait_for(proc.wait(), timeout=60)
                    except TimeoutError:
                        proc.kill()
                        await proc.wait()
                        raise
                    if status != expected:
                        raise RuntimeError(f"Kling fixture {step} exited {status}, expected {expected}")
                print(f"KLING3_NEW_STAGE_RECOVERY_VERIFIED {phase}", flush=True)
            finally:
                await redis.delete(scope, f"{scope}:job")
    finally:
        await redis.aclose()


if __name__ == "__main__":
    guard()
    asyncio.run(child(os.environ["REDIS_URL"], sys.argv[1], sys.argv[2]))
