from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from safe_errors import redact_secrets

from kling45_kie import (
    Kling45KieError,
    Kling45TaskFailedError,
    Kling45TaskPendingError,
    create_kling45_task,
    extract_kie_task_id,
    get_kling45_task,
    normalize_kling45_task,
)


async def run_kling45_task_and_wait(
    *,
    prompt: str,
    duration: int,
    resolution: str = "1080p",
    aspect_ratio: str = "16:9",
    start_frame_url: Optional[str] = None,
    end_frame_url: Optional[str] = None,
    resume_task_id: str = "",
    on_task_id: Optional[Callable[[str], Any]] = None,
    poll_interval_sec: float = 3.0,
    max_poll_interval_sec: float = 30.0,
    timeout_sec: int = 1800,
    transport=None,
    api_token=None,
) -> Tuple[str, Dict[str, Any], str]:
    """Create once, persist taskId before polling, and resume only by known taskId."""
    task_id = str(resume_task_id or "").strip()
    raw_task: Dict[str, Any] = {}
    # Explicit injection is used by the non-billable staging app. Production
    # continues to use the adapter's configured transport and credentials.
    network = {"transport": transport, "api_token": api_token} if transport is not None else {}

    if not task_id and on_task_id is None:
        raise Kling45KieError("A durable taskId persistence callback is required before creating a Kling 4.5 task")

    if not task_id:
        raw_task = await create_kling45_task(
            prompt=prompt,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            start_frame_url=start_frame_url,
            end_frame_url=end_frame_url,
            **network,
        )
        task_id = str(extract_kie_task_id(raw_task) or "").strip()
        if not task_id:
            # The create request may have been accepted. Do not retry it here.
            raise Kling45TaskPendingError("KIE submission returned no taskId; reconcile before another submission")
        if on_task_id is not None:
            try:
                maybe = on_task_id(task_id)
                if hasattr(maybe, "__await__"):
                    await maybe
            except Exception as exc:
                # The provider task exists. Keep the queue item pending and never
                # refund or submit another task until taskId persistence recovers.
                raise Kling45TaskPendingError(f"Kling 4.5 taskId persistence failed; resume task {task_id}: {redact_secrets(exc)}") from exc

    loop = asyncio.get_running_loop()
    started = loop.time()
    delay = max(1.0, float(poll_interval_sec))
    max_delay = max(delay, float(max_poll_interval_sec))
    last: Dict[str, Any] = raw_task

    while True:
        try:
            last = await get_kling45_task(task_id, **network)
        except Kling45TaskPendingError:
            raise
        except Kling45KieError as exc:
            raise Kling45TaskPendingError(f"Kling 4.5 status is inconclusive; keep task {task_id}: {exc}") from exc

        normalized = normalize_kling45_task(last)
        status = str(normalized.get("status") or "").lower()
        if status == "failed":
            raise Kling45TaskFailedError(
                normalized.get("error_message") or f"Kling 4.5 task {task_id} failed: {normalized.get('provider_status')}"
            )
        video_url = str(normalized.get("video_url") or "").strip()
        if status == "succeeded" and video_url:
            return task_id, last, video_url

        elapsed = loop.time() - started
        if elapsed >= max(1, int(timeout_sec)):
            raise Kling45TaskPendingError(f"Kling 4.5 task {task_id} is still running after {timeout_sec}s")
        await asyncio.sleep(min(delay, max(0.0, int(timeout_sec) - elapsed)))
        delay = min(max_delay, delay * 1.5)
