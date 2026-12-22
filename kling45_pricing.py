from __future__ import annotations

import math
from typing import Any

KLING45_DISPLAY_NAME = "Kling 4.5 Preview"
KLING45_MODEL_SLUG = "kling-4.5-preview"

# NABEX token face value is 9 RUB. KIE's currently published promotional
# costs are approximately 3.67 RUB/sec at 480p and 14.77 RUB/sec at 1080p
# using the 2026-12-19 USD/RUB reference rate. Against Kling's published
# non-promotional prices ($0.049/$0.197 per second), the same retail rates
# still preserve approximately a 54% gross-margin floor at that FX snapshot.
KLING45_TOKENS_PER_SEC = {
    "480p": 1,
    "1080p": 4,
}
KLING45_ALLOWED_DURATIONS = range(3, 46)
KLING45_ALLOWED_RESOLUTIONS = frozenset(KLING45_TOKENS_PER_SEC)


def normalize_kling45_price_resolution(value: Any) -> str:
    normalized = str(value or "1080p").strip().lower().replace(" ", "")
    if normalized not in KLING45_ALLOWED_RESOLUTIONS:
        raise ValueError("Kling 4.5 resolution must be 480p or 1080p")
    return normalized


def normalize_kling45_price_duration(value: Any) -> int:
    try:
        numeric_duration = float(value)
        if not math.isfinite(numeric_duration) or not numeric_duration.is_integer():
            raise ValueError("duration is not an integer")
        duration = int(numeric_duration)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Kling 4.5 duration must be an integer from 3 to 45 seconds")
    if duration not in KLING45_ALLOWED_DURATIONS:
        raise ValueError("Kling 4.5 duration must be from 3 to 45 seconds")
    return duration


def calculate_kling45_price(resolution: Any, duration: Any) -> int:
    normalized_resolution = normalize_kling45_price_resolution(resolution)
    normalized_duration = normalize_kling45_price_duration(duration)
    return int(math.ceil(KLING45_TOKENS_PER_SEC[normalized_resolution] * normalized_duration))


def kling45_price_label(resolution: Any, duration: Any) -> str:
    tokens = calculate_kling45_price(resolution, duration)
    return f"{tokens} ток."
