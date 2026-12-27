"""Mock ToAPIs adapter for the isolated Seedance Fast queue acceptance run."""
import os
from uuid import uuid4
from urllib.parse import urlsplit

from toapis_staging import STAGING_SERVICE

STAGING_WORKER = "srv-d8md6pjtqb8s73bugts0"
STAGING_SERVICES = {STAGING_SERVICE, STAGING_WORKER}
STAGING_REDIS_HOST = "red-d8mcur3bc2fs73dr2d4g"
DATABASE_HOST = "hdvxbqublximmgbmmybl.supabase.co"
TRIAL_PROMPTS = {"nabex fast website robot": "website", "nabex fast telegram robot": "telegram"}
FAILURE_PROMPT = "nabex fast simulated failure"


def is_test_prompt(prompt):
    return prompt.strip().casefold() in {*TRIAL_PROMPTS, FAILURE_PROMPT}


def enabled(model):
    return os.getenv("RENDER_SERVICE_ID") in STAGING_SERVICES


async def run(input_payload, on_task_id):
    prompt = input_payload["prompt"].strip().casefold()
    if (os.getenv("RENDER_SERVICE_ID") != STAGING_WORKER
            or urlsplit(os.environ["REDIS_URL"]).hostname != STAGING_REDIS_HOST
            or urlsplit(os.environ["SUPABASE_URL"]).hostname != DATABASE_HOST
            or input_payload.get("resolution") != "480p" or input_payload.get("duration") != 4
            or not is_test_prompt(prompt)):
        raise RuntimeError("Unsupported staging mock request")
    print("FAST_QUEUE_MOCK model=seedance-2-fast resolution=480p seconds=4 prompt=" + prompt, flush=True)
    if prompt == FAILURE_PROMPT:
        raise RuntimeError("ToAPIs mock rejected Fast fixture")
    from billing_db import supabase
    path = os.environ["KLING45_PILOT_TELEGRAM_ID"] + "/qa/nabex-fast480-bae8f19c8b.mp4"
    result = supabase.storage.from_(os.getenv("WORKSPACE_VIDEOS_BUCKET", "workspace-videos")).create_signed_url(path, 1800)
    url = result["signedURL"]
    if urlsplit(url).hostname != DATABASE_HOST:
        raise RuntimeError("Unexpected staging result origin")
    await on_task_id("mock-fast-" + uuid4().hex)
    return url