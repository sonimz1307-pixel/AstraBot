"""Seedance Standard acceptance adapter for the isolated NABEX staging services."""

import asyncio
import os
from urllib.parse import urlsplit

from toapis_staging import STAGING_SERVICE, request_task, robot_payload


STAGING_SERVICES = {STAGING_SERVICE, "srv-d8md6pjtqb8s73bugts0"}
STAGING_WORKER = "srv-d8md6pjtqb8s73bugts0"
STAGING_REDIS_HOST = "red-d8mcur3bc2fs73dr2d4g"
TRIAL_PREFIX = "nabex:stage:toapis:standard:720p:v1"
TRIAL_PROMPTS = {
    "nabex standard website robot": "website",
    "nabex standard telegram robot": "telegram",
}
FAILURE_PROMPT = "nabex standard simulated failure"
TELEGRAM_REPLAY_PROMPT = "nabex standard telegram delivery replay"


def is_test_prompt(prompt):
    return prompt.strip().casefold() in {*TRIAL_PROMPTS, FAILURE_PROMPT, TELEGRAM_REPLAY_PROMPT}


def enabled(model):
    return (
        model == "seedance-kie-720p"
        and os.getenv("RENDER_SERVICE_ID") in STAGING_SERVICES
        and os.getenv("NABEX_STAGE_TOAPIS_STANDARD") == "1"
    )


async def run(input_payload, on_task_id):
    prompt = input_payload["prompt"].strip().casefold()
    if prompt == FAILURE_PROMPT:
        raise RuntimeError("Staging ToAPIs: simulated provider rejection")
    replay = prompt == TELEGRAM_REPLAY_PROMPT
    if replay and os.getenv("RENDER_SERVICE_ID") != STAGING_WORKER:
        raise RuntimeError("Only the staging Telegram worker can replay delivery")
    channel = "telegram" if replay else TRIAL_PROMPTS.get(prompt)
    if not channel or input_payload["duration"] != 4:
        raise RuntimeError("Staging ToAPIs accepts only the 4-second robot tests")

    key = os.environ["TOAPIS_STANDARD_TRIAL_KEY"]
    state_key = f"{TRIAL_PREFIX}:{channel}"
    redis_url = os.environ["NABEX_STAGE_TOAPIS_REDIS_URL"]
    if urlsplit(redis_url).hostname != STAGING_REDIS_HOST:
        raise RuntimeError("Staging ToAPIs requires the isolated staging Redis")

    import redis.asyncio as redis

    async with redis.from_url(redis_url, decode_responses=True) as store:
        if replay:
            task_id = await store.get(state_key)
        else:
            business_id = f"nabex-stage-standard-720p-{channel}-v1"
            payload = robot_payload(os.environ["TOAPIS_ROBOT_URL"], business_id)
            payload["model"] = "seedance-2"
            # An ambiguous submission keeps its reservation to prevent a second generation.
            if not await store.set(state_key, "reserved", nx=True):
                raise RuntimeError("Staging ToAPIs: this test was already submitted")
            created = await asyncio.to_thread(request_task, key, payload=payload)
            task_id = created.get("id")
        if not isinstance(task_id, str) or not task_id.startswith("tsk_vid_") or not task_id[8:].isalnum():
            raise RuntimeError("Staging ToAPIs returned no valid task ID")
        if replay:
            if not await store.set(f"{state_key}:delivery-replay:{task_id}", "reserved", nx=True):
                raise RuntimeError("Staging ToAPIs: delivery replay was already queued")
        else:
            await store.set(state_key, task_id)
        await on_task_id(task_id)
        for _ in range(120):
            result = await asyncio.to_thread(request_task, key, task_id=task_id)
            status = result.get("status")
            if status in {"failed", "cancelled", "canceled"}:
                raise RuntimeError(f"Staging ToAPIs task ended with status {status}")
            if status in {"completed", "succeeded", "success"}:
                for file in (result.get("result") or {}).get("data") or []:
                    for field in ("fallback_url", "url"):
                        video = file.get(field) or ""
                        url = urlsplit(video)
                        if url.scheme == "https" and url.hostname in {"files.toapis.xyz", "files.toapis.com"}:
                            return video
                # A completed status can arrive before the output URL is published.
                # Keep polling the same task, without buying another generation.
            await asyncio.sleep(5)
    raise RuntimeError("Staging ToAPIs did not publish an approved MP4 in time; check the reserved task")

