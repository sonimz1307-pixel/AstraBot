from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, Optional

import httpx
from safe_errors import redact_secrets

KIE_API_BASE = (os.getenv("KIE_API_BASE") or "https://api.kie.ai").strip().rstrip("/")
KIE_API_TOKEN = (os.getenv("KIE_API_TOKEN") or os.getenv("KIE_API_KEY") or os.getenv("KIE_TOKEN") or "").strip()
CREATE_PATH = "/api/v1/jobs/createTask"
STATUS_PATH = "/api/v1/jobs/recordInfo"
TEXT_MODEL = "kling-4.5-preview/text-to-video"
IMAGE_MODEL = "kling-4.5-preview/image-to-video"
ALLOWED_RESOLUTIONS = {"480p", "1080p"}
ALLOWED_ASPECT_RATIOS = {"auto", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}


class Kling45KieError(RuntimeError):
    pass


class Kling45TaskPendingError(Kling45KieError):
    """The provider task exists or may exist; do not submit a second task or refund."""


class Kling45TaskFailedError(Kling45KieError):
    """KIE explicitly reported a terminal failed/cancelled task."""


def _headers(token: Optional[str] = None) -> Dict[str, str]:
    token = KIE_API_TOKEN if token is None else token
    if not token:
        raise Kling45KieError("KIE_API_TOKEN is not configured")
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def normalize_kling45_resolution(value: Any) -> str:
    normalized = str(value or "1080p").strip().lower().replace(" ", "")
    if normalized not in ALLOWED_RESOLUTIONS:
        raise Kling45KieError("Kling 4.5 resolution must be 480p or 1080p")
    return normalized


def normalize_kling45_prompt(value: Any) -> str:
    prompt = str(value or "").strip()
    if not prompt:
        raise Kling45KieError("Kling 4.5 prompt is required")
    english_chars = sum(1 for char in prompt if ord(char) < 128)
    other_chars = len(prompt) - english_chars
    weighted_budget = english_chars / 52000.0 + other_chars / 22000.0
    if weighted_budget > 1.0:
        raise Kling45KieError(
            "Kling 4.5 prompt exceeds the documented weighted character limit"
        )
    return prompt


def normalize_kling45_duration(value: Any) -> int:
    try:
        numeric_duration = float(value)
        if not math.isfinite(numeric_duration) or not numeric_duration.is_integer():
            raise ValueError("duration is not an integer")
        duration = int(numeric_duration)
    except (TypeError, ValueError, OverflowError):
        raise Kling45KieError("Kling 4.5 duration must be an integer from 3 to 45 seconds")
    if duration < 3 or duration > 45:
        raise Kling45KieError("Kling 4.5 duration must be from 3 to 45 seconds")
    return duration


def normalize_kling45_aspect_ratio(value: Any) -> str:
    normalized = str(value or "auto").strip().lower()
    if normalized not in ALLOWED_ASPECT_RATIOS:
        raise Kling45KieError("Unsupported Kling 4.5 aspect ratio")
    return normalized


def extract_kie_task_id(payload: Dict[str, Any]) -> Optional[str]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    value = data.get("taskId") or data.get("task_id") or payload.get("taskId") or payload.get("task_id")
    return str(value).strip() if value else None


def _safe_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def normalize_kling45_task(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    state = str(data.get("state") or data.get("status") or "").strip().lower()
    result = _safe_json(data.get("resultJson") or data.get("result_json") or data.get("result") or {})
    video_url = None
    if isinstance(result, dict):
        urls = result.get("resultUrls") or result.get("video_urls") or []
        if isinstance(urls, list):
            video_url = next((str(item).strip() for item in urls if isinstance(item, str) and item.strip()), None)
        video_url = video_url or result.get("videoUrl") or result.get("video_url") or result.get("url")
    elif isinstance(result, list):
        video_url = next((str(item).strip() for item in result if isinstance(item, str) and item.startswith(("https://", "http://"))), None)
    if state in {"success", "succeeded", "completed", "complete", "done", "finished"} and video_url:
        status = "succeeded"
    elif state in {"fail", "failed", "error", "cancel", "cancelled", "canceled"}:
        status = "failed"
    elif state in {"queue", "queued", "pending", "waiting"}:
        status = "queued"
    else:
        status = "processing"
    return {
        "task_id": extract_kie_task_id(payload),
        "status": status,
        "provider_status": state or "unknown",
        "video_url": video_url,
        "error_message": redact_secrets(str(data.get("failMsg") or data.get("errorMessage") or "")) or None,
    }


async def create_kling45_task(
    *,
    prompt: str,
    duration: int,
    resolution: str = "1080p",
    aspect_ratio: str = "16:9",
    start_frame_url: Optional[str] = None,
    end_frame_url: Optional[str] = None,
    request_id: Optional[str] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    api_token: Optional[str] = None,
) -> Dict[str, Any]:
    # KIE permits an empty prompt for first-frame Image-to-Video.
    prompt_text = normalize_kling45_prompt(prompt) if str(prompt or '').strip() or not start_frame_url else ''
    duration_value = normalize_kling45_duration(duration)
    resolution_value = normalize_kling45_resolution(resolution)
    aspect_value = normalize_kling45_aspect_ratio(aspect_ratio)
    start_url = str(start_frame_url or "").strip()
    end_url = str(end_frame_url or "").strip()
    if end_url and not start_url:
        raise Kling45KieError("Kling 4.5 Image-to-Video requires a start frame when an end frame is supplied")
    if bool(start_url) != bool(end_url) and end_url:
        raise Kling45KieError("An end frame cannot be used without a start frame")

    model = IMAGE_MODEL if start_url else TEXT_MODEL
    input_data: Dict[str, Any] = {
        "prompt": prompt_text,
        "resolution": resolution_value,
        "duration": duration_value,
    }
    if not start_url:
        input_data["aspect_ratio"] = aspect_value
    else:
        input_data["first_frame_url"] = start_url
        if end_url:
            input_data["last_frame_url"] = end_url

    headers = _headers(api_token)
    if request_id:
        headers["x-request-id"] = str(request_id)
    payload = {"model": model, "input": input_data}
    try:
        async with httpx.AsyncClient(timeout=120.0, transport=transport) as client:
            response = await client.post(f"{KIE_API_BASE}{CREATE_PATH}", headers=headers, json=payload)
    except Exception as exc:
        # A transport exception is ambiguous: KIE may have accepted the task.
        raise Kling45TaskPendingError(f"Kling 4.5 submission outcome is unknown: {redact_secrets(exc)}") from exc
    if response.status_code >= 500:
        # A gateway/server error can happen after the provider accepted the job.
        # Preserve the debit and reconcile; never blindly resubmit or refund.
        raise Kling45TaskPendingError(f"KIE createTask HTTP {response.status_code}; submission outcome is ambiguous")
    if not 200 <= response.status_code < 300:
        raise Kling45KieError(f"KIE createTask HTTP {response.status_code}: {redact_secrets(response.text)[:1000]}")
    try:
        data = response.json()
    except Exception as exc:
        raise Kling45TaskPendingError("KIE returned an unreadable createTask response; submission outcome is unknown") from exc
    if not isinstance(data, dict):
        raise Kling45TaskPendingError("KIE returned an unexpected createTask payload; submission outcome is ambiguous")
    provider_code = data.get("code")
    if provider_code not in (None, 0, 200, "0", "200"):
        try:
            code_number = int(provider_code)
        except (TypeError, ValueError):
            code_number = 0
        if code_number >= 500 or code_number == 0:
            raise Kling45TaskPendingError(f"KIE createTask returned an ambiguous provider code: {redact_secrets(data)}")
        raise Kling45KieError(f"KIE createTask rejected request: {redact_secrets(data)}")
    if not extract_kie_task_id(data):
        raise Kling45TaskPendingError("KIE accepted the request without a taskId; reconcile before retrying")
    return data


async def get_kling45_task(task_id: str, *, transport=None, api_token=None) -> Dict[str, Any]:
    task_id_text = str(task_id or "").strip()
    if not task_id_text:
        raise Kling45KieError("Kling 4.5 taskId is required")
    try:
        async with httpx.AsyncClient(timeout=60.0, transport=transport) as client:
            response = await client.get(f"{KIE_API_BASE}{STATUS_PATH}", headers=_headers(api_token), params={"taskId": task_id_text})
    except Exception as exc:
        raise Kling45TaskPendingError(f"Kling 4.5 status request failed: {redact_secrets(exc)}") from exc
    if not 200 <= response.status_code < 300:
        raise Kling45TaskPendingError(f"KIE status HTTP {response.status_code}; keep task for recovery")
    try:
        payload = response.json()
    except Exception as exc:
        raise Kling45TaskPendingError("KIE returned an unreadable status response") from exc
    if not isinstance(payload, dict) or payload.get("code") not in (None, 0, 200, "0", "200"):
        raise Kling45TaskPendingError("KIE status response is not conclusive")
    return payload
