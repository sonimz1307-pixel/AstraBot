"""Muse Video 2 settings supported by the NABEX video pilot."""

import os
from urllib.parse import urlsplit


MODEL = "muse-video-2"
KEY_ENV = "TOAPIS_MUSE_VIDEO2_KEY"
LABEL = "Muse Video 2"
PRICES = {5: 2, 10: 4}
RESOLUTION = "720p"
EXPORT_RESOLUTIONS = (RESOLUTION, "1080p", "4K")
RATIOS = ("9:16", "16:9")
MODES = ("text_to_video", "image_to_video")


def enabled():
    return os.getenv("NABEX_MUSE_VIDEO2_ENABLED", "").strip() == "1"


def token_price(duration):
    if type(duration) is not int or duration not in PRICES:
        raise ValueError("Muse Video 2: выберите 5 или 10 секунд.")
    return PRICES[duration]


def validate_options(prompt, mode, duration, aspect_ratio, resolution):
    token_price(duration)
    if mode not in MODES or aspect_ratio not in RATIOS or resolution not in EXPORT_RESOLUTIONS:
        raise ValueError("Muse Video 2: текст или стартовый кадр, экспорт 720p, 1080p или 4K, формат 9:16 или 16:9.")
    if not prompt.strip() or len(prompt.strip()) > 8000:
        raise ValueError("Введите описание ролика длиной до 8000 символов.")


def build_payload(source, business_id):
    prompt = source["prompt"].strip()
    mode = source["mode"]
    duration = source["duration"]
    ratio = source["aspect_ratio"]
    validate_options(prompt, mode, duration, ratio, source["resolution"])
    if any(source.get(field) for field in (
        "last_frame_url", "reference_image_urls", "reference_video_urls", "reference_audio_urls",
    )):
        raise ValueError("Muse Video 2: поддерживается один стартовый кадр.")
    payload = {
        "model": MODEL,
        "client_business_id": business_id,
        "prompt": prompt,
        "duration": duration,
        "aspect_ratio": ratio,
        "resolution": RESOLUTION,
        "generate_audio": True,
    }
    frame = source.get("first_frame_url")
    if mode == "image_to_video":
        parsed = urlsplit(frame or "")
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
            raise ValueError("Стартовый кадр должен быть доступен по HTTPS.")
        payload["first_frame_image"] = frame
    elif frame:
        raise ValueError("Для стартового кадра выберите режим «Из изображения».")
    return payload
