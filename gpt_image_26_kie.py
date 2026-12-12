"""KIE Market adapter for GPT Image 2.6 Flare and Sunburst."""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Callable, Optional, Sequence

import httpx

API_BASE = (os.getenv("KIE_API_BASE") or "https://api.kie.ai").rstrip("/")
CREATE_TIMEOUT = float(os.getenv("KIE_GPT_IMAGE_26_CREATE_TIMEOUT_SECONDS", "60"))
MAX_WAIT = float(os.getenv("KIE_GPT_IMAGE_26_MAX_WAIT_SECONDS", "900"))
MAX_REFERENCE_IMAGES = 16
ALLOWED_MODELS = {"gpt-image-2.6-flare", "gpt-image-2.6-sunburst"}
ALLOWED_RATIOS = {"auto", "1:1", "3:2", "2:3", "4:3", "3:4", "5:4", "4:5", "16:9", "9:16", "2:1", "1:2", "21:9", "9:21", "3:1", "1:3"}
ALLOWED_QUALITIES = {"low", "medium", "high"}
ALLOWED_BACKGROUNDS = {"auto", "opaque", "transparent"}
ALLOWED_FORMATS = {"png", "webp", "jpeg"}
PENDING_STATES = {"waiting", "queuing", "queued", "generating", "processing", "pending", "submitted", "created", "running"}
FAILED_STATES = {"fail", "failed", "failure", "error"}


class GPTImage26KIEError(RuntimeError):
    """KIE rejected or failed a GPT Image 2.6 task."""


class GPTImage26TaskFailed(GPTImage26KIEError):
    """Explicit terminal failure returned by the task status endpoint."""


class GPTImage26PreflightError(GPTImage26KIEError):
    """A configuration failure known to occur before a provider task is submitted."""


class GPTImage26KIEPendingError(GPTImage26KIEError):
    """A KIE task exists but its final state could not be confirmed."""


def normalize_model(value: Any) -> str:
    model = str(value or "").strip().lower()
    if model not in ALLOWED_MODELS:
        raise ValueError("Unsupported GPT Image 2.6 KIE model")
    return model


def _model_id(model: str, image_to_image: bool) -> str:
    family = "flare" if normalize_model(model).endswith("flare") else "sunburst"
    operation = "image-to-image" if image_to_image else "text-to-image"
    return f"gpt-image-2-6/{family}-{operation}"


def _extract_image_url(value: Any) -> Optional[str]:
    if isinstance(value, str):
        raw = value.strip()
        if raw.startswith(("https://", "http://")):
            return raw
        if raw.startswith(("{", "[")):
            try:
                return _extract_image_url(json.loads(raw))
            except (TypeError, ValueError):
                return None
        return None
    if isinstance(value, list):
        for item in value:
            found = _extract_image_url(item)
            if found:
                return found
        return None
    if isinstance(value, dict):
        for key in ("imageUrl", "image_url", "url", "resultUrl", "result_url", "downloadUrl", "download_url", "resultUrls", "result_urls", "images", "outputs", "urls", "output", "data", "result"):
            found = _extract_image_url(value.get(key))
            if found:
                return found
    return None


def _extension(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return "webp"
    return "png"


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    token: str,
    params: Optional[dict] = None,
    payload: Optional[dict] = None,
) -> dict:
    response = await client.request(
        method,
        f"{API_BASE}{path}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        params=params,
        json=payload,
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400:
        raise GPTImage26KIEError(f"KIE request failed (HTTP {response.status_code})")
    # KIE may report application errors in a HTTP 200 response.
    if isinstance(body, dict) and str(body.get("code", "200")) not in {"0", "200"}:
        code = body.get("code")
        message = str(body.get("msg") or body.get("message") or "KIE API error")
        raise GPTImage26KIEError(f"KIE API error {code}: {message}")
    if not isinstance(body, dict):
        raise GPTImage26KIEError("KIE returned an invalid response")
    return body


async def handle_gpt_image_26_kie(
    prompt: str,
    *,
    model: str,
    mode: str = "text_to_image",
    source_image_urls: Sequence[str] = (),
    aspect_ratio: str = "auto",
    resolution: str = "1K",
    quality: str = "medium",
    background: str = "auto",
    output_format: str = "png",
    api_token: Optional[str] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    before_submit: Optional[Callable[[], Any]] = None,
    on_task_id: Optional[Callable[[str], Any]] = None,
    on_task_complete: Optional[Callable[[dict], Any]] = None,
    resume_task_id: str = "",
) -> tuple[bytes, str]:
    """Create a KIE task, poll its status, then download the generated image.

    GPT Image 2.6 KIE model pages currently document 1K resolution. No paid
    provider request is made until this function is explicitly called.
    """
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt or len(clean_prompt) > 32000:
        raise ValueError("Prompt must contain 1–32000 characters")
    selected_model = normalize_model(model)
    mode_key = str(mode or "text_to_image").strip().lower()
    image_to_image = mode_key in {"image_to_image", "i2i", "edit"}
    refs = list(dict.fromkeys(str(url).strip() for url in (source_image_urls or ()) if str(url).strip()))
    if len(refs) > MAX_REFERENCE_IMAGES:
        raise ValueError("At most 16 reference images are supported")
    if image_to_image and not refs:
        raise ValueError("GPT Image 2.6 image-to-image requires at least one reference image")
    if not image_to_image and refs:
        # Keep explicit references meaningful; the caller must select edit mode.
        raise ValueError("Reference images require image_to_image mode")

    ratio = str(aspect_ratio or "auto").strip().lower()
    if image_to_image and ratio == "match_input_image":
        ratio = "auto"
        omit_aspect_ratio = True
    else:
        omit_aspect_ratio = False
    if ratio not in ALLOWED_RATIOS:
        raise ValueError("Unsupported GPT Image 2.6 aspect ratio")
    resolution_key = str(resolution or "1K").strip().upper()
    if resolution_key not in {"1K", "2K", "4K"}:
        raise ValueError("Unsupported GPT Image 2.6 resolution")
    quality_key = str(quality or "medium").strip().lower()
    background_key = str(background or "auto").strip().lower()
    format_key = str(output_format or "png").strip().lower()
    if quality_key not in ALLOWED_QUALITIES:
        raise ValueError("Unsupported GPT Image 2.6 quality")
    if background_key not in ALLOWED_BACKGROUNDS:
        raise ValueError("Unsupported GPT Image 2.6 background")
    if format_key not in ALLOWED_FORMATS:
        raise ValueError("Unsupported GPT Image 2.6 output format")
    if background_key == "transparent" and format_key == "jpeg":
        raise ValueError("Transparent background requires PNG or WebP")

    token = str(api_token if api_token is not None else (os.getenv("KIE_API_TOKEN") or os.getenv("KIE_API_KEY") or "")).strip()
    if not token:
        raise GPTImage26PreflightError("KIE_API_TOKEN is not configured")

    input_data = {
        "prompt": clean_prompt,
        "resolution": resolution_key,
        "output_format": format_key,
        "quality": quality_key,
    }
    if not omit_aspect_ratio:
        input_data["aspect_ratio"] = ratio
    if resolution_key == "1K":
        input_data["background"] = background_key
    if image_to_image:
        input_data["input_urls"] = refs

    create_payload = {
        "model": _model_id(selected_model, image_to_image),
        "input": input_data,
    }
    timeout = httpx.Timeout(CREATE_TIMEOUT, connect=30.0)
    async with httpx.AsyncClient(timeout=timeout, transport=transport, follow_redirects=True) as client:
        task_id = str(resume_task_id or "").strip()
        if not task_id:
            if before_submit is not None:
                marker = before_submit()
                if hasattr(marker, "__await__"):
                    await marker
            try:
                created = await _request_json(client, "POST", "/api/v1/jobs/createTask", token=token, payload=create_payload)
                data = created.get("data") if isinstance(created.get("data"), dict) else {}
                task_id = str(data.get("taskId") or "").strip()
            except (httpx.HTTPError, GPTImage26KIEError) as exc:
                raise GPTImage26KIEPendingError("KIE submission outcome unknown; do not resubmit") from exc
            if not task_id:
                raise GPTImage26KIEPendingError("KIE submission returned no taskId; do not resubmit")
        if on_task_id is not None:
            try:
                callback_result = on_task_id(task_id)
                if hasattr(callback_result, "__await__"):
                    await callback_result
            except Exception as exc:
                raise GPTImage26KIEPendingError(f"KIE task {task_id} persistence failed") from exc

        started = time.monotonic()
        delays = (2, 3, 5, 8, 13, 21, 34, 55)
        attempt = 0
        result_url = ""
        while time.monotonic() - started < MAX_WAIT:
            try:
                status_payload = await _request_json(
                    client, "GET", "/api/v1/jobs/recordInfo", token=token, params={"taskId": task_id}
                )
            except (GPTImage26KIEError, httpx.HTTPError) as exc:
                # The provider task already exists. A status API error is not proof
                # that generation failed, so preserve the charge and resume by taskId.
                raise GPTImage26KIEPendingError(f"KIE task {task_id} status is temporarily unavailable") from exc
            task = status_payload.get("data") if isinstance(status_payload.get("data"), dict) else {}
            state = str(task.get("state") or "").strip().lower()
            if state == "success":
                result_url = _extract_image_url(task.get("resultJson"))
                if not result_url:
                    raise GPTImage26KIEPendingError("KIE task succeeded without a result image URL")
                if on_task_complete is not None:
                    callback_result = on_task_complete(dict(task))
                    if hasattr(callback_result, "__await__"):
                        await callback_result
                break
            if state in FAILED_STATES:
                reason = str(task.get("failMsg") or task.get("failCode") or "KIE generation failed")
                raise GPTImage26TaskFailed(reason[:500])
            if state not in PENDING_STATES:
                raise GPTImage26KIEPendingError(f"KIE task {task_id} has unknown state: {state or 'empty'}")
            await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
            attempt += 1
        if not result_url:
            raise GPTImage26KIEPendingError(f"KIE task {task_id} is still pending; do not submit a duplicate task")

        try:
            image_response = await client.get(result_url)
            image_response.raise_for_status()
            image_bytes = image_response.content
        except httpx.HTTPError as exc:
            raise GPTImage26KIEPendingError(f"KIE task {task_id} image download failed") from exc
        if not image_bytes:
            raise GPTImage26KIEPendingError("KIE returned an empty image")
        return image_bytes, _extension(image_bytes)
