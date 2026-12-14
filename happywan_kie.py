"""Shared HappyWan request and provider-cost contract. Not wired to live generation.
Both surfaces must use server-measured reference durations, not client estimates.
Prime pricing intentionally fails closed until KIE rates are verified.
"""
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from urllib.parse import urlsplit

MODELS = {"standard": "happywan/video", "prime": "happywan/video-prime"}
STANDARD_CREDITS_PER_SECOND = {"480P": 10, "720P": 20, "1080P": 40}
RATIOS = {"adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
MODES = {"auto", "reference", "edit", "extend"}


def _url(value):
    if not isinstance(value, str):
        raise ValueError("Media URL must be a string")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Expected HTTP(S) media URL")
    return value


def _urls(values, limit):
    if not isinstance(values, (tuple, list)) or len(values) > limit:
        raise ValueError("Invalid reference list or count")
    return [_url(value) for value in values]


def _seconds(value):
    try:
        seconds = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid media duration") from None
    if not seconds.is_finite() or not 2 <= seconds <= 45:
        raise ValueError("Media duration must be 2–45 seconds")
    return seconds


def build_happywan_request(
    *, tier="standard", prompt="", resolution="720P", duration=5,
    aspect_ratio="adaptive", audio=True, mode="auto", first_frame_url="",
    last_frame_url="", reference_image_urls=(), reference_video_urls=(),
    reference_audio_urls=(), measured_video_seconds=(), measured_audio_seconds=(),
    output_format="mp4", return_last_frame=False,
):
    if tier not in MODELS or resolution not in STANDARD_CREDITS_PER_SECOND:
        raise ValueError("Unsupported HappyWan tier or resolution")
    if mode not in MODES or aspect_ratio not in RATIOS:
        raise ValueError("Unsupported HappyWan mode or aspect ratio")
    if type(duration) is not int or (duration != -1 and not 2 <= duration <= 45):
        raise ValueError("Duration must be -1 or an integer from 2 to 45")
    if not isinstance(prompt, str) or len(prompt) > 20000:
        raise ValueError("Invalid prompt")
    if type(audio) is not bool or type(return_last_frame) is not bool:
        raise ValueError("Expected boolean options")
    if output_format not in {"mp4", "mov"}:
        raise ValueError("Unsupported output format")
    images = _urls(reference_image_urls, 50)
    videos = _urls(reference_video_urls, 10)
    audios = _urls(reference_audio_urls, 10)
    frames = {key: _url(value) for key, value in (
        ("first_frame_url", first_frame_url), ("last_frame_url", last_frame_url)
    ) if value}
    if frames and (images or videos or audios):
        raise ValueError("Keyframes cannot be combined with reference media")
    if not (prompt.strip() or frames or images or videos or audios):
        raise ValueError("Prompt or media is required")
    if mode == "reference" and not (images or videos or audios):
        raise ValueError("Reference mode requires reference media")
    if mode in {"edit", "extend"} and (len(videos) != 1 or aspect_ratio != "adaptive"):
        raise ValueError("Edit/extend require one video and adaptive aspect ratio")
    if mode == "edit" and duration != -1:
        raise ValueError("Edit requires automatic duration")
    if len(measured_video_seconds) != len(videos) or len(measured_audio_seconds) != len(audios):
        raise ValueError("Server-measured media durations are required")
    video_seconds = sum((_seconds(x) for x in measured_video_seconds), Decimal(0))
    audio_seconds = sum((_seconds(x) for x in measured_audio_seconds), Decimal(0))
    if video_seconds > 45 or audio_seconds > 45:
        raise ValueError("Combined reference duration exceeds 45 seconds")
    max_output_seconds = 45 if duration == -1 else duration
    if video_seconds + max_output_seconds > 90:
        raise ValueError("Combined input and output video duration exceeds 90 seconds")
    payload = {
        "prompt": prompt.strip(), "resolution": resolution, "duration": duration,
        "aspect_ratio": aspect_ratio, "audio": audio, "reference_task_type": mode,
        "output_format": output_format, "return_last_frame": return_last_frame,
        "nsfw_checker": True, **frames,
    }
    for key, values in (("reference_image_urls", images), ("reference_video_urls", videos),
                        ("reference_audio_urls", audios)):
        if values:
            payload[key] = values
    return {"model": MODELS[tier], "input": payload}


def quote_happywan_provider_credits(*, measured_video_seconds=(), **options):
    """Conservative provider-credit reservation, not the NABEX sale tariff.
    Automatic output duration is reserved at 45s; reconcile actual charges later.
    Only trusted, server-measured durations may be passed by the application.
    """
    request = build_happywan_request(measured_video_seconds=measured_video_seconds, **options)
    if request["model"] != MODELS["standard"]:
        raise ValueError("Prime tariff unverified; generation must remain disabled")
    payload = request["input"]
    seconds = sum((_seconds(x) for x in measured_video_seconds), Decimal(0))
    seconds += 45 if payload["duration"] == -1 else payload["duration"]
    return int((seconds * STANDARD_CREDITS_PER_SECOND[payload["resolution"]]).to_integral_value(rounding=ROUND_CEILING))
