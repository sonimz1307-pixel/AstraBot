"""MAGI-2 request and fixed token price for the Workspace."""

from urllib.parse import urlsplit


MODEL = "magi-2"
KEY_ENV = "TOAPIS_MAGI2_KEY"
TOKENS_PER_FIVE_SECONDS = 7
EXPORT_RESOLUTIONS = ("720p", "1080p", "4K")
ASPECT_RATIOS = frozenset({"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"})
MODES = {
    "text_to_video": "text_to_video",
    "image_to_video": "first_frame_image_to_video",
    "omni_reference": "reference_to_video",
}


def token_price(duration: int) -> int:
    if type(duration) is not int or not 4 <= duration <= 30:
        raise ValueError("MAGI-2 duration must be an integer from 4 to 30 seconds")
    return (duration * TOKENS_PER_FIVE_SECONDS + 4) // 5


def queued_token_price(duration: int, quoted_tokens: int | None) -> int:
    current = token_price(duration)
    legacy = 3 * duration
    if quoted_tokens is None:
        # Jobs already queued before this tariff did not carry a price.
        return legacy
    if type(quoted_tokens) is not int or quoted_tokens not in (current, legacy):
        raise ValueError("Invalid MAGI-2 price on queued job")
    return quoted_tokens


def validate_options(prompt: str, mode: str, duration: int, aspect_ratio: str) -> None:
    token_price(duration)
    if mode not in MODES:
        raise ValueError("Unsupported MAGI-2 video mode")
    if not prompt or len(prompt) > 8000:
        raise ValueError("MAGI-2 prompt must contain 1 to 8000 characters")
    if aspect_ratio not in ASPECT_RATIOS:
        raise ValueError("Unsupported MAGI-2 aspect ratio")


def build_payload(source: dict, business_id: str) -> dict:
    prompt = source["prompt"].strip()
    mode = source["mode"]
    duration = source["duration"]
    ratio = source["aspect_ratio"]
    validate_options(prompt, mode, duration, ratio)
    validate_export_resolution(source.get("resolution"))

    payload = {
        "model": MODEL,
        "video_generation_mode": MODES[mode],
        "client_business_id": business_id,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": ratio,
        "resolution": "1080p",
        "generate_audio": bool(source["generate_audio"]),
    }
    if mode == "image_to_video":
        payload["image_urls"] = [_media_url(source.get("first_frame_url"))]
        if source.get("last_frame_url"):
            payload["last_frame_url"] = _media_url(source["last_frame_url"])
    elif mode == "omni_reference":
        for medium, limit in (("image", 10), ("video", 5), ("audio", 5)):
            urls = source.get(f"reference_{medium}_urls") or ()
            if len(urls) > limit:
                raise ValueError(f"MAGI-2 accepts at most {limit} {medium} references")
            if urls:
                payload[f"{medium}_urls"] = [_media_url(url) for url in urls]
        if not any(name in payload for name in ("image_urls", "video_urls", "audio_urls")):
            raise ValueError("MAGI-2 requires at least one media reference")
    return payload


def validate_export_resolution(resolution: str | None) -> None:
    if resolution not in EXPORT_RESOLUTIONS:
        raise ValueError("Выберите разрешение экспорта MAGI-2: 720p, 1080p или 4K.")


def _media_url(value: str | None) -> str:
    parsed = urlsplit(value or "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise ValueError("MAGI-2 media must use an HTTPS URL without embedded credentials")
    return value
