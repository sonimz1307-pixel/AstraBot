"""Nano Banana 3 KIE adapter; not exposed to production routes yet."""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlsplit

import httpx
from gpt_image_26_kie import (
    CREATE_TIMEOUT, MAX_WAIT, FAILED_STATES, PENDING_STATES,
    GPTImage26KIEError as NanoBanana3KIEError,
    GPTImage26PreflightError as NanoBanana3PreflightError,
    GPTImage26KIEPendingError as NanoBanana3PendingError,
    GPTImage26TaskFailed as NanoBanana3TaskFailed,
    _request_json, _extract_image_url, _extension,
)

# Provider credits, NOT NABEX customer tokens.
KIE_CREDITS = {"1K": 4, "2K": 6, "4K": 9, "8K": 18}
MAX_REFERENCE_IMAGES = 14
# Conservative initial subset of aspect ratios; can be expanded after UI review.
ALLOWED_RATIOS = {"auto", "1:1", "2:3", "3:2", "1:4", "4:1", "3:4", "4:3", "4:5", "5:4", "1:8", "8:1", "9:16", "16:9", "21:9"}
ALLOWED_FORMATS = {"png", "jpeg", "webp"}


def build_payload(prompt: str, *, mode: str = "text_to_image",
                  source_image_urls: Sequence[str] = (),
                  aspect_ratio: str = "auto", resolution: str = "1K",
                  background: str = "auto", output_format: str = "png") -> dict:
    clean = str(prompt or "").strip()
    if not clean or len(clean) > 20000:
        raise ValueError("Prompt must contain 1–20000 characters")
    if mode not in {"text_to_image", "image_to_image"}:
        raise ValueError("Unsupported Nano Banana 3 mode")
    refs = list(source_image_urls or ())
    if len(refs) > MAX_REFERENCE_IMAGES:
        raise ValueError("At most 14 reference images")
    for ref in refs:
        if not isinstance(ref, str):
            raise ValueError("Invalid reference URL")
        url = urlsplit(ref)
        if url.scheme != "https" or not url.hostname or url.username or url.password or "/file/bot" in url.path.lower():
            raise ValueError("References must use approved HTTPS storage URLs")
    if bool(refs) != (mode == "image_to_image"):
        raise ValueError("Reference images require image_to_image mode")
    ratio = str(aspect_ratio).strip().lower()
    if ratio == "match_input_image":
        ratio = "auto"
    size = str(resolution).strip().upper()
    bg = str(background).strip().lower()
    fmt = str(output_format).strip().lower()
    if ratio not in ALLOWED_RATIOS or size not in KIE_CREDITS:
        raise ValueError("Unsupported aspect ratio or resolution")
    if bg not in {"auto", "opaque", "transparent"} or fmt not in ALLOWED_FORMATS:
        raise ValueError("Unsupported background or format")
    if bg == "transparent" and fmt == "jpeg":
        raise ValueError("Transparent background requires PNG or WebP")
    return {"model": "nano-banana-3", "input": {
        "prompt": clean, "image_input": refs, "aspect_ratio": ratio,
        "resolution": size, "background": bg, "output_format": fmt,
    }}


async def handle_nano_banana_3_kie(
    prompt: str, *, mode: str = "text_to_image",
    source_image_urls: Sequence[str] = (), aspect_ratio: str = "auto",
    resolution: str = "1K", background: str = "auto", output_format: str = "png",
    api_token: Optional[str] = None, transport: Optional[httpx.AsyncBaseTransport] = None,
    before_submit: Optional[Callable[[], Any]] = None,
    on_task_id: Optional[Callable[[str], Any]] = None,
    on_task_complete: Optional[Callable[[dict], Any]] = None,
    resume_task_id: str = "",
) -> tuple[bytes, str]:
    try:
        create_payload = build_payload(prompt, mode=mode, source_image_urls=source_image_urls,
            aspect_ratio=aspect_ratio, resolution=resolution, background=background,
            output_format=output_format)
    except ValueError as exc:
        raise NanoBanana3PreflightError(str(exc)) from exc
    token = str(api_token if api_token is not None else (os.getenv("KIE_API_TOKEN") or os.getenv("KIE_API_KEY") or "")).strip()
    if not token:
        raise NanoBanana3PreflightError("KIE_API_TOKEN is not configured")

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
            except (httpx.HTTPError, NanoBanana3KIEError) as exc:
                raise NanoBanana3PendingError("KIE submission outcome unknown; do not resubmit") from exc
            if not task_id:
                raise NanoBanana3PendingError("KIE submission returned no taskId; do not resubmit")
        if on_task_id is not None:
            try:
                callback_result = on_task_id(task_id)
                if hasattr(callback_result, "__await__"):
                    await callback_result
            except Exception as exc:
                raise NanoBanana3PendingError(f"KIE task {task_id} persistence failed") from exc

        started = time.monotonic()
        delays = (2, 3, 5, 8, 13, 21, 34, 55)
        attempt = 0
        result_url = ""
        while time.monotonic() - started < MAX_WAIT:
            try:
                status_payload = await _request_json(
                    client, "GET", "/api/v1/jobs/recordInfo", token=token, params={"taskId": task_id}
                )
            except (NanoBanana3KIEError, httpx.HTTPError) as exc:
                # The provider task already exists. A status API error is not proof
                # that generation failed, so preserve the charge and resume by taskId.
                raise NanoBanana3PendingError(f"KIE task {task_id} status is temporarily unavailable") from exc
            task = status_payload.get("data") if isinstance(status_payload.get("data"), dict) else {}
            state = str(task.get("state") or "").strip().lower()
            if state == "success":
                returned_task_id = str(task.get("taskId") or task_id).strip()
                if returned_task_id != task_id:
                    raise NanoBanana3PendingError("KIE returned a different task ID")
                returned_model = str(task.get("model") or "").strip()
                if returned_model and returned_model != "nano-banana-3":
                    raise NanoBanana3PendingError("KIE returned an unexpected model")
                result_url = _extract_image_url(task.get("resultJson"))
                if not result_url:
                    raise NanoBanana3PendingError("KIE task succeeded without a result image URL")
                if on_task_complete is not None:
                    callback_result = on_task_complete(dict(task))
                    if hasattr(callback_result, "__await__"):
                        await callback_result
                break
            if state in FAILED_STATES:
                reason = str(task.get("failMsg") or task.get("failCode") or "KIE generation failed")
                raise NanoBanana3TaskFailed(reason[:500])
            if state not in PENDING_STATES:
                raise NanoBanana3PendingError(f"KIE task {task_id} has unknown state: {state or 'empty'}")
            await asyncio.sleep(delays[min(attempt, len(delays) - 1)])
            attempt += 1
        if not result_url:
            raise NanoBanana3PendingError(f"KIE task {task_id} is still pending; do not submit a duplicate task")

        try:
            image_response = await client.get(result_url)
            image_response.raise_for_status()
            image_bytes = image_response.content
        except httpx.HTTPError as exc:
            raise NanoBanana3PendingError(f"KIE task {task_id} image download failed") from exc
        if not image_bytes:
            raise NanoBanana3PendingError("KIE returned an empty image")
        return image_bytes, _extension(image_bytes)
