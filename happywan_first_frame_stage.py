"""HappyWan first-frame acceptance with no network path to a provider."""

import asyncio
from hashlib import sha256
from io import BytesIO
import json
import os
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from PIL import Image, ImageOps


API = "srv-d8m6vjjsq97s73a41fhg"
WORKER = "srv-d8md6pjtqb8s73bugts0"
DATABASE = "hdvxbqublximmgbmmybl.supabase.co"
REDIS = "red-d8mcur3bc2fs73dr2d4g"
QUEUE = "stage-happywan-first-frame"
BACKEND = "toapis-stage-first-frame"
BUCKET = "trend-beta-results"
FIXTURE = "https://nabex-backend-stage.onrender.com/staging/fixtures/robot-stage25-720p.mp4"
FAIL_PROMPT = "NABEX HappyWan stage reject first frame"


def allowed(service):
    db = urlsplit(os.getenv("SUPABASE_URL", ""))
    redis = urlsplit(os.getenv("HAPPYWAN_REDIS_URL") or os.getenv("REDIS_URL", ""))
    return (os.getenv("RENDER_SERVICE_ID") == service
            and os.getenv("NABEX_STAGE_TOAPIS_STANDARD") == "1"
            and os.getenv("NABEX_STAGE_HAPPYWAN_FIRST_FRAME") == "1"
            and db.scheme == "https" and db.hostname == DATABASE
            and redis.scheme in {"redis", "rediss"} and redis.hostname == REDIS)


def upload_frame(user_id, raw, content_type):
    if not (allowed(API) or allowed(WORKER)):
        raise RuntimeError("HappyWan fixture upload requires the isolated staging services")
    from billing_db import supabase

    _valid_image(raw)
    if content_type != "image/png":
        with Image.open(BytesIO(raw)) as image:
            buffer = BytesIO()
            ImageOps.exif_transpose(image).convert("RGB").save(buffer, format="PNG")
            raw = buffer.getvalue()
    if len(raw) > 30 * 1024 * 1024:
        raise ValueError("Staging first frame exceeds HappyWan limits")
    path = f"happywan-first-frame/{int(user_id)}/{sha256(raw).hexdigest()}.png"
    bucket = supabase.storage.from_(BUCKET)
    bucket.upload(path, raw, file_options={"content-type": "image/png", "upsert": "true"})
    signed = bucket.create_signed_url(path, 24 * 60 * 60)
    url = signed.get("signedURL") or signed.get("signedUrl")
    if not url or not _is_staging_frame(url):
        raise RuntimeError("Unexpected staging frame URL")
    return url


def _is_staging_frame(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.netloc == DATABASE and
            parsed.path.startswith(f"/storage/v1/object/sign/{BUCKET}/happywan-first-frame/"))


def _valid_image(raw):
    with Image.open(BytesIO(raw)) as image:
        if not all(240 <= side <= 8000 for side in image.size):
            raise ValueError("Staging first-frame dimensions outside HappyWan limits")
        image.verify()


def transport(job_id):
    if not allowed(WORKER):
        raise RuntimeError("HappyWan ToAPIs stub requires the isolated staging worker")
    task_id = "tsk_vid_" + UUID(job_id).hex

    async def mock(request):
        from happywan_transport import TOAPIS_URL
        from queue_redis import get_redis

        redis = await get_redis(QUEUE)
        key = "stage:happywan:first-frame:" + task_id
        if request.method == "POST" and str(request.url) == TOAPIS_URL:
            body = json.loads(request.content)
            roles = body.get("image_with_roles") or []
            if (body.get("model") != "happywan" or body.get("client_business_id") != job_id
                or len(roles) != 1 or roles[0].get("role") != "first_frame"
                or not _is_staging_frame(roles[0].get("url", ""))
                or body.get("video_with_roles") or body.get("audio_with_roles")):
                raise ValueError("Unexpected staging HappyWan first-frame payload")
            async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
                response = await client.get(roles[0]["url"])
                response.raise_for_status()
            if len(response.content) > 30 * 1024 * 1024:
                raise ValueError("Staging first frame exceeds HappyWan limits")
            await asyncio.to_thread(_valid_image, response.content)
            checksum = sha256(response.content).hexdigest()
            await redis.hset(key, mapping={"frame_http": response.status_code, "frame_sha256": checksum,
                                          "failed": int(body.get("prompt") == FAIL_PROMPT)})
            await redis.hincrby(key, "posts", 1)
            await redis.expire(key, 86400)
            print(f"HAPPYWAN_STAGE_FRAME job={job_id} http={response.status_code} sha256={checksum}", flush=True)
            return httpx.Response(200, json={"id": task_id})
        if request.method == "GET" and str(request.url) == TOAPIS_URL + "/" + task_id:
            state = await redis.hgetall(key)
            if not state:
                return httpx.Response(404)
            result = {"id": task_id, "status": "failed" if state["failed"] == "1" else "completed"}
            if result["status"] == "completed":
                result["result"] = {"data": [{"url": FIXTURE}]}
            return httpx.Response(200, json=result)
        raise RuntimeError("Unexpected request to the HappyWan ToAPIs stub")

    return httpx.MockTransport(mock)
