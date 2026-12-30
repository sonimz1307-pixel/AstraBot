"""Offline ToAPIs transport installed exclusively by the verified staging worker."""
import base64
import json
import os
import re
from io import BytesIO
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

import httpx
from PIL import Image
import seedance_standard_toapis as adapter
from queue_redis import get_redis
from seedance_toapis_stage import DATABASE_HOST, FAILURE_PROMPT, TRIAL_PROMPTS


async def fixture(request):
    redis = await get_redis()
    prefix = "nabex:qa:fast480:mock:"
    if request.method == "POST":
        payload = json.loads(request.content)
        prompt = payload.get("prompt")
        if payload.get("model") == "magi-2.5":
            if (payload.get("resolution"), payload.get("duration")) != ("1080p", 5):
                return httpx.Response(422)
            mode = payload.get("video_generation_mode")
            if mode not in {"text_to_video", "reference_to_video"} or (mode == "reference_to_video" and not payload.get("video_urls")):
                return httpx.Response(422)
            if prompt not in {"NABEX MAGI25 ROBOT", "NABEX MAGI25 FAILURE"}:
                return httpx.Response(422)
        elif payload.get("model") == "magi-2":
            if (payload.get("resolution"), payload.get("duration"), payload.get("aspect_ratio"), prompt) not in {
                ("1080p", 5, "9:16", "MAGI-2 STAGING LEDGER SUCCESS"),
                ("1080p", 5, "9:16", "MAGI-2 STAGING LEDGER FAILURE"),
                ("1080p", 5, "9:16", "MAGI-2 STAGING FIRST FRAME"),
                ("1080p", 15, "9:16", "NABEX MAGI2 OFFLINE 4K"),
                ("1080p", 15, "9:16", "NABEX MAGI2 OFFLINE 4K FAILURE"),
            }:
                return httpx.Response(422)
            if prompt == "MAGI-2 STAGING FIRST FRAME":
                urls = payload.get("image_urls", [])
                if len(urls) != 1 or payload.get("video_generation_mode") != "first_frame_image_to_video":
                    return httpx.Response(422)
                url = urlsplit(urls[0])
                if (url.scheme != "https" or url.netloc != DATABASE_HOST or url.fragment
                        or not re.fullmatch(r"/storage/v1/object/sign/trend-beta-results/"
                                            r"workspace_image_inputs/\d+/\d{4}/\d{2}/\d{2}/magi2_first_frame_[a-f0-9]{32}\.png", url.path)):
                    return httpx.Response(422)
                query = parse_qs(url.query)
                if set(query) != {"token"} or len(query["token"]) != 1:
                    return httpx.Response(422)
                try:
                    segment = query["token"][0].split(".")[1]
                    claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
                    ttl = claims["exp"] - claims["iat"]
                except (IndexError, ValueError, KeyError, TypeError):
                    return httpx.Response(422)
                if ttl != 86400:
                    return httpx.Response(422)
                async with httpx.AsyncClient(timeout=20, follow_redirects=False) as storage:
                    frame = await storage.get(urls[0])
                if frame.status_code != 200:
                    return httpx.Response(422, json={"storage_status": frame.status_code})
                try:
                    with Image.open(BytesIO(frame.content)) as image:
                        if image.format != "PNG":
                            return httpx.Response(422)
                        image.verify()
                except (OSError, ValueError, SyntaxError):
                    return httpx.Response(422)
                print(f"MAGI_STAGE_FRAME status=200 ttl={ttl} bytes={len(frame.content)} sha256={sha256(frame.content).hexdigest()} "
                      f"job={payload['client_business_id']}", flush=True)
        elif ((payload.get("model"), payload.get("resolution")) not in {("seedance-2-fast", "480p"), ("seedance-2", "1080p"), ("seedance-2-5", "480p"), ("seedance-2-5", "720p")}
                or payload.get("duration") != 4 or prompt not in {*TRIAL_PROMPTS, FAILURE_PROMPT}):
            return httpx.Response(422)
        business = payload["client_business_id"]
        if payload["model"] == "seedance-2-5":
            count_key = prefix + "posts:" + business
            async with redis.pipeline(transaction=True) as pipe:
                await pipe.incr(count_key).expire(count_key, 86400).execute()
        task = "tsk_vid_" + sha256(business.encode()).hexdigest()[:32]
        row = json.dumps({"id": task, "client_business_id": business, "prompt": prompt, "resolution": payload["resolution"], "model": payload["model"]})
        for key in (business, task):
            await redis.set(prefix + key, row, ex=86400)
        return httpx.Response(200, json={"id": task})
    key = request.url.path.rsplit("/", 1)[-1]
    value = await redis.get(prefix + key)
    if not value:
        return httpx.Response(404)
    row = json.loads(value)
    prompt = row.pop("prompt")
    if row.get("model") == "seedance-2-5" and await redis.exists(prefix + "hold:" + row["client_business_id"]):
        row["status"] = "processing"
    elif prompt in {FAILURE_PROMPT, "MAGI-2 STAGING LEDGER FAILURE", "NABEX MAGI25 FAILURE", "NABEX MAGI2 OFFLINE 4K FAILURE"}:
        row["status"] = "failed"
    elif row.get("model") == "seedance-2-5":
        url = f"https://nabex-backend-stage.onrender.com/staging/fixtures/robot-stage25-{row['resolution']}.mp4"
        row.update(status="completed", result={"data": [{"url": url}]})
    elif row.get("model") == "magi-2" and prompt == "NABEX MAGI2 OFFLINE 4K":
        url = "https://nabex-backend-stage.onrender.com/staging/fixtures/magi2-15s-4k.mp4"
        row.update(status="completed", result={"data": [{"url": url}]})
    elif row.get("resolution") == "1080p":
        url = "https://nabex-backend-stage.onrender.com/staging/fixtures/standard-1080p.mp4"
        row.update(status="completed", result={"data": [{"url": url}]})
    else:
        from billing_db import supabase
        path = os.environ["KLING45_PILOT_TELEGRAM_ID"] + "/qa/nabex-fast480-bae8f19c8b.mp4"
        bucket = supabase.storage.from_(os.getenv("WORKSPACE_VIDEOS_BUCKET", "workspace-videos"))
        url = bucket.create_signed_url(path, 1800)["signedURL"]
        if urlsplit(url).hostname != DATABASE_HOST:
            raise RuntimeError("Fixture must come from staging Storage")
        row.update(status="completed", result={"data": [{"url": url}]})
    return httpx.Response(200, json=row)


def install():
    if os.environ.get("RENDER_SERVICE_ID") != "srv-d8md6pjtqb8s73bugts0":
        raise RuntimeError("Staging worker required")
    adapter.MEDIA_HOSTS = {DATABASE_HOST, "nabex-backend-stage.onrender.com"}
    adapter._client = lambda model: httpx.AsyncClient(transport=httpx.MockTransport(fixture))
    from magi25_stage import seedance_standard_toapis as magi25
    magi25.MEDIA_HOSTS.update(adapter.MEDIA_HOSTS)
    os.environ["TOAPIS_MAGI25_KEY"] = "staging-fixture"
    os.environ["TOAPIS_MAGI2_KEY"] = "staging-fixture"
