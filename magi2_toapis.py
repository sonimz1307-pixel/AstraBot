"""MAGI-2 request and fixed token price for the Workspace."""

from urllib.parse import urlsplit


MODEL = "magi-2"
MODEL_25 = "magi-2.5"
KEY_ENV = "TOAPIS_MAGI2_KEY"
TOKENS_PER_FIVE_SECONDS = 8
MAGI25_TOKENS_PER_FIVE_SECONDS = 7
PREVIOUS_TOKENS_PER_FIVE_SECONDS = 7
EXPORT_RESOLUTIONS = ("720p", "1080p", "4K")
ASPECT_RATIOS = frozenset({"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"})
MODES = {
    "text_to_video": "text_to_video",
    "image_to_video": "first_frame_image_to_video",
    "omni_reference": "reference_to_video",
}


def token_price(duration: int, *, model: str = MODEL) -> int:
    if type(duration) is not int or not 4 <= duration <= 30:
        raise ValueError("MAGI-2 duration must be an integer from 4 to 30 seconds")
    per_five = MAGI25_TOKENS_PER_FIVE_SECONDS if model == MODEL_25 else TOKENS_PER_FIVE_SECONDS
    return (duration * per_five + 4) // 5


def magi25_price(duration: int, reference_ms: int = 0) -> int:
    base = token_price(duration, model=MODEL_25)
    if type(reference_ms) is not int or reference_ms < 0:
        raise ValueError("Invalid video reference length")
    # Preserve the margin of the rounded no-reference tariff at $0.072/$0.050 per second.
    output_cost = 72 * duration * 1000
    return base + (base * 50 * reference_ms + output_cost - 1) // output_cost


def queued_token_price(duration: int, quoted_tokens: int | None, *, model: str = MODEL, reference_ms: int = 0) -> int:
    current = magi25_price(duration, reference_ms) if model == MODEL_25 else token_price(duration, model=model)
    if model == MODEL_25:
        if type(quoted_tokens) is not int or quoted_tokens != current:
            raise ValueError("Invalid MAGI-2.5 price on queued job")
        return quoted_tokens
    legacy = 3 * duration
    if quoted_tokens is None:
        # Jobs already queued before this tariff did not carry a price.
        return legacy
    previous = (duration * PREVIOUS_TOKENS_PER_FIVE_SECONDS + 4) // 5
    if type(quoted_tokens) is not int or quoted_tokens not in (current, previous, legacy):
        raise ValueError("Invalid MAGI-2 price on queued job")
    return quoted_tokens


def validate_options(prompt: str, mode: str, duration: int, aspect_ratio: str, *, model: str = MODEL) -> None:
    if model not in (MODEL, MODEL_25):
        raise ValueError("Unknown MAGI model")
    token_price(duration)
    if mode not in MODES:
        raise ValueError("Unsupported MAGI-2 video mode")
    prompt_limit = 15000 if model == MODEL_25 else 8000
    if not prompt or len(prompt) > prompt_limit:
        raise ValueError(f"Prompt must contain 1 to {prompt_limit} characters")
    if aspect_ratio not in ASPECT_RATIOS:
        raise ValueError("Unsupported MAGI-2 aspect ratio")
    if model == MODEL_25 and mode == "image_to_video" and aspect_ratio == "21:9":
        raise ValueError("MAGI-2.5 does not accept 21:9 with a first frame")


def build_payload(source: dict, business_id: str, *, model: str = MODEL) -> dict:
    prompt = source["prompt"].strip()
    mode = source["mode"]
    duration = source["duration"]
    ratio = source["aspect_ratio"]
    validate_options(prompt, mode, duration, ratio, model=model)
    validate_export_resolution(source.get("resolution"))

    payload = {
        "model": model,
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
        limits = (50, 10, 10) if model == MODEL_25 else (10, 5, 5)
        for medium, limit in zip(("image", "video", "audio"), limits):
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
