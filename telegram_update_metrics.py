"""Privacy-safe, low-cardinality timing fields for Telegram worker diagnostics."""
from __future__ import annotations

from typing import Any, Optional


_MESSAGE_FIELDS = (
    "photo",
    "video",
    "video_note",
    "voice",
    "audio",
    "document",
    "sticker",
    "contact",
    "location",
    "text",
    "caption",
)
_UPDATE_KEYS = (
    "callback_query",
    "message",
    "edited_message",
    "inline_query",
    "chosen_inline_result",
    "pre_checkout_query",
    "shipping_query",
    "chat_member",
    "my_chat_member",
)


def telegram_update_kind(update: Any) -> str:
    """Return only the update's broad type; never inspect or return user content."""
    if not isinstance(update, dict):
        return "invalid"

    for key in _UPDATE_KEYS:
        payload = update.get(key)
        if payload is None:
            continue
        if key in ("message", "edited_message"):
            if not isinstance(payload, dict):
                return f"{key}_other"
            for field in _MESSAGE_FIELDS:
                value = payload.get(field)
                if value not in (None, "", [], False):
                    return f"{key}_{field}"
            return f"{key}_other"
        return key

    return "unknown"


def _ms(value: Optional[float]) -> str:
    if value is None:
        return "na"
    return str(max(0, int(round(float(value)))))


def format_webhook_enqueue_timing(update: Any, enqueue_ms: float, outcome: str) -> str:
    """Build a log line containing timing and type only, never IDs or payloads."""
    safe_outcome = outcome if outcome in ("success", "error") else "unknown"
    return (
        "[tg_webhook] event=enqueue_timing "
        f"type={telegram_update_kind(update)} "
        f"enqueue_ms={_ms(enqueue_ms)} outcome={safe_outcome}"
    )


def format_worker_update_timing(
    *,
    update_kind: str,
    received_age_ms: Optional[float],
    handler_ms: Optional[float],
    finalize_ms: Optional[float],
    total_ms: float,
    attempt: int,
    outcome: str,
    age_slow: bool,
) -> str:
    """Build a low-cardinality worker timing line with no update/user identifiers."""
    safe_kind = update_kind if update_kind in {
        "invalid", "unknown", "callback_query", "message_other",
        "message_photo", "message_video", "message_video_note",
        "message_voice", "message_audio", "message_document",
        "message_sticker", "message_contact", "message_location",
        "message_text", "message_caption", "edited_message_other",
        "edited_message_photo", "edited_message_video", "edited_message_video_note",
        "edited_message_voice", "edited_message_audio", "edited_message_document",
        "edited_message_sticker", "edited_message_contact", "edited_message_location",
        "edited_message_text", "edited_message_caption", "edited_message",
        "inline_query", "chosen_inline_result", "pre_checkout_query",
        "shipping_query", "chat_member", "my_chat_member",
    } else "unknown"
    safe_outcome = outcome if outcome in {
        "success", "retry", "dead", "error", "cancelled", "finalize_error",
    } else "error"
    return (
        "[tg_update_worker] event=update_timing "
        f"type={safe_kind} age_ms={_ms(received_age_ms)} "
        f"handler_ms={_ms(handler_ms)} finalize_ms={_ms(finalize_ms)} "
        f"total_ms={_ms(total_ms)} attempt={max(1, int(attempt or 1))} "
        f"outcome={safe_outcome} age_slow={1 if age_slow else 0}"
    )
