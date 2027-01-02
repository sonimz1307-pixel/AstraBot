"""Midjourney tasks through the ToAPIs unified API."""

import os
import re
from urllib.parse import urlsplit

import httpx


BASE_URL = "https://api.toapis.com/v1/midjourney"
VIDEO_QUALITIES = {"480p": "standard", "720p": "720p"}
IMAGE_SPEEDS = {"relaxed", "fast", "turbo"}
IMAGE_VERSIONS = {"6.1", "7", "8.1", "8.2"}
_TASK_ID = re.compile(r"tsk_(?:img|vid)_[A-Za-z0-9_-]+")


class ToAPIsMidjourneyError(RuntimeError):
    pass


def enabled():
    return os.getenv("MIDJOURNEY_PROVIDER", "legnext").strip().lower() == "toapis"


def hd_enabled():
    return enabled() and os.getenv("TOAPIS_MIDJOURNEY_HD_ENABLED", "").strip() == "1"


def video_enabled():
    return os.getenv("TOAPIS_MIDJOURNEY_VIDEO_ENABLED", "").strip() == "1"


def video_cost(quality):
    if not video_enabled() or quality not in VIDEO_QUALITIES:
        return None
    value = os.getenv(f"TOAPIS_MIDJOURNEY_VIDEO_{quality.upper()}_TOKENS", "").strip()
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,5}", value) else None


def owns_task(task_id):
    return bool(_TASK_ID.fullmatch(str(task_id or "")))


def valid_media_url(value):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    return url.scheme == "https" and bool(url.hostname) and not (
        url.username or url.password or url.hostname == "api.telegram.org"
    )


async def _request(method, path, payload=None):
    key = (os.getenv("TOAPIS_MIDJOURNEY_KEY") or "").strip()
    if not key:
        raise ToAPIsMidjourneyError("TOAPIS_MIDJOURNEY_KEY is not configured")
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.request(
                method, f"{BASE_URL}/{path}", json=payload,
                headers={"Authorization": f"Bearer {key}"},
            )
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPStatusError as exc:
        raise ToAPIsMidjourneyError(f"ToAPIs Midjourney HTTP {exc.response.status_code}") from exc
    except (httpx.RequestError, ValueError) as exc:
        raise ToAPIsMidjourneyError("ToAPIs Midjourney response could not be verified") from exc
    if not isinstance(result, dict):
        raise ToAPIsMidjourneyError("Unexpected ToAPIs Midjourney response")
    return result


async def _submit(action, payload, *, request=None):
    response = await (request or _request)("POST", f"generations/{action}", {"model": "midjourney", **payload})
    task_id = response.get("id")
    expected_prefix = "tsk_vid_" if action == "video" else "tsk_img_"
    if not owns_task(task_id) or not task_id.startswith(expected_prefix):
        raise ToAPIsMidjourneyError("ToAPIs Midjourney did not return a valid task ID")
    return {"job_id": task_id}


async def imagine(prompt, *, speed="fast", version=None):
    if not prompt or len(prompt) > 1024:
        raise ToAPIsMidjourneyError("Midjourney prompt must contain 1–1024 characters")
    if speed not in IMAGE_SPEEDS or (version and version not in IMAGE_VERSIONS):
        raise ToAPIsMidjourneyError("Unsupported ToAPIs Midjourney speed or version")
    payload = {"prompt": prompt, "speed": speed}
    if version:
        payload["version"] = f"v{version}"
    return await _submit("imagine", payload)


async def follow_up(task_id, action, *, speed="fast", index=None, prompt=None):
    if not owns_task(task_id) or not task_id.startswith("tsk_img_"):
        raise ToAPIsMidjourneyError("Expected a ToAPIs Midjourney image task")
    if action not in {"reroll", "high-variation", "low-variation", "upscale"} or speed not in IMAGE_SPEEDS:
        raise ToAPIsMidjourneyError("Unsupported ToAPIs Midjourney action or speed")
    payload = {"task_id": task_id, "speed": speed}
    if action != "reroll":
        if type(index) is not int or not 1 <= index <= 4:
            raise ToAPIsMidjourneyError("Midjourney image index must be from 1 to 4")
        payload["index"] = index
    if prompt:
        payload["prompt"] = prompt
    return await _submit(action, payload)


async def animate(image_url, prompt, *, quality, end_url=None, request=None):
    if quality not in VIDEO_QUALITIES or not valid_media_url(image_url) or (end_url and not valid_media_url(end_url)):
        raise ToAPIsMidjourneyError("Expected a hosted image and Midjourney 480p or 720p")
    if not prompt or len(prompt) > 1024:
        raise ToAPIsMidjourneyError("Midjourney prompt must contain 1–1024 characters")
    payload = {"prompt": prompt, "image_urls": [image_url], "video_type": VIDEO_QUALITIES[quality], "batch_size": 1}
    if end_url:
        payload["image_urls"].append(end_url)
    return await _submit("video", payload, request=request)


async def get_task(task_id, *, request=None):
    if not owns_task(task_id):
        raise ToAPIsMidjourneyError("Invalid ToAPIs Midjourney task ID")
    result = await (request or _request)("GET", task_id)
    status = str(result.get("status") or "").lower()
    if status in {"queued", "in_progress", "pending", "processing"}:
        return {"job_id": task_id, "status": status}
    if status != "completed":
        return {"job_id": task_id, "status": "failed", "error": {"message": "ToAPIs Midjourney task failed"}}

    is_video = task_id.startswith("tsk_vid_")
    kind = "video_urls" if is_video else "image_urls"
    urls = [url for url in (result.get(kind) or []) if valid_media_url(url)]
    if not urls:
        urls = [item["url"] for item in (result.get("result") or {}).get("data", [])
                if isinstance(item, dict) and valid_media_url(item.get("url"))]
    if not urls:
        raise ToAPIsMidjourneyError("Completed ToAPIs Midjourney task has no usable media URL")
    return {"job_id": task_id, "status": "completed", "output": {kind: urls}}
