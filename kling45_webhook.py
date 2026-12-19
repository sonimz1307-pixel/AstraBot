from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from typing import Any, Mapping


class KieWebhookVerificationError(ValueError):
    pass


def verify_kie_webhook_signature(
    *,
    task_id: Any,
    timestamp: Any,
    signature: Any,
    secret: str | None = None,
    now: int | None = None,
    max_age_sec: int = 300,
) -> bool:
    """Verify KIE's documented HMAC: base64(HMAC-SHA256(taskId.timestamp, key))."""
    task = str(task_id or "").strip()
    timestamp_text = str(timestamp or "").strip()
    signature_text = str(signature or "").strip()
    key = str(secret if secret is not None else os.getenv("KIE_WEBHOOK_HMAC_KEY", "")).strip()
    if not task or not timestamp_text or not signature_text:
        raise KieWebhookVerificationError("Missing KIE webhook taskId, timestamp or signature")
    if not key:
        raise KieWebhookVerificationError("KIE_WEBHOOK_HMAC_KEY is not configured")
    try:
        timestamp_seconds = int(timestamp_text)
    except (TypeError, ValueError):
        raise KieWebhookVerificationError("Invalid KIE webhook timestamp") from None
    current = int(time.time()) if now is None else int(now)
    if abs(current - timestamp_seconds) > max(1, int(max_age_sec)):
        raise KieWebhookVerificationError("KIE webhook timestamp is outside the allowed replay window")

    message = f"{task}.{timestamp_seconds}".encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), message, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode("ascii")
    if not hmac.compare_digest(expected, signature_text):
        raise KieWebhookVerificationError("Invalid KIE webhook signature")
    return True


def extract_kie_webhook_task_id(payload: Mapping[str, Any]) -> str:
    data = payload.get("data")
    if not isinstance(data, Mapping):
        data = payload
    task_id = data.get("taskId") or data.get("task_id")
    return str(task_id or "").strip()
