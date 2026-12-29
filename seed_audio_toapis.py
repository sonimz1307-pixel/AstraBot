"""Seed Audio video dubbing on ToAPIs."""

import asyncio
import math
import os
from urllib.parse import urlsplit

import httpx

MODEL = "doubao-seed-audio-1-5"
KEY_ENV = "TOAPIS_SEED_AUDIO_KEY"
ENDPOINT = "https://api.toapis.com/v1/audios/generations"
SECONDS_PER_TOKEN = 5
MAX_INPUT_BYTES = 20 * 1024 * 1024
MAX_SUBTITLE_BYTES = 512 * 1024
TARGET_LANGUAGES = {"en": "Английский", "ru": "Русский", "de": "Немецкий", "fr": "Французский", "es-ES": "Испанский"}


class DubbingFailed(Exception):
    """A rejection or terminal failure that can be refunded."""


class DubbingPending(Exception):
    """The provider or file storage should be retried with the same job ID."""


def quote(duration: float) -> tuple[int, int]:
    if not math.isfinite(duration) or not 4 <= duration <= 360:
        raise ValueError("Длительность видео должна быть от 4 до 360 секунд.")
    seconds = math.ceil(duration)
    return seconds, (seconds + SECONDS_PER_TOKEN - 1) // SECONDS_PER_TOKEN


async def _request(client, method, url, **kwargs):
    try:
        response = await client.request(method, url, **kwargs)
    except httpx.TransportError as exc:
        raise DubbingPending("ToAPIs временно недоступен") from exc
    if response.status_code in {408, 429} or response.status_code >= 500:
        raise DubbingPending("ToAPIs временно недоступен")
    if not response.is_success:
        raise DubbingFailed("ToAPIs отклонил запрос")
    try:
        data = response.json()
    except ValueError as exc:
        raise DubbingPending("ToAPIs вернул неполный ответ") from exc
    return data


async def dub(source_url, language, job_id, task_id, persist_task):
    key = os.getenv(KEY_ENV, "").strip()
    if not key:
        raise DubbingPending("Seed Audio не настроен на воркере")
    async with httpx.AsyncClient(timeout=40, headers={"Authorization": f"Bearer {key}"}) as client:
        if not task_id:
            response = await _request(client, "POST", ENDPOINT, json={
                "model": MODEL,
                "client_business_id": f"nabex-dubbing-{job_id}",
                "content": [{"type": "video_url", "role": "dubbing_video", "video_url": {"url": source_url}}],
                "output_format": "mp3",
                "dubbing_config": {"target_language": language},
                "include": ["video_url", "subtitles.srt"],
            })
            task_id = str(response.get("id") or "")
            if not task_id.startswith("tsk_aud_") or not task_id.replace("_", "").isalnum():
                raise DubbingPending("ToAPIs не подтвердил идентификатор задачи")
            await persist_task(task_id)
        for _ in range(40):
            result = await _request(client, "GET", f"{ENDPOINT}/{task_id}")
            if result.get("status") == "failed":
                raise DubbingFailed("Не удалось перевести видео")
            if result.get("status") == "completed":
                return _artifacts(result.get("result") or {})
            await asyncio.sleep(5)
    raise DubbingPending("Перевод ещё обрабатывается")


def _artifacts(result):
    video = result.get("video_url")
    subtitles = next((item.get("url") for item in result.get("subtitles") or [] if item.get("format") == "srt"), None)
    if not all(_safe_output_url(url) for url in (video, subtitles)):
        raise DubbingFailed("ToAPIs не вернул MP4 и SRT")
    return video, subtitles


def _safe_output_url(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and not parts.username and parts.hostname in {
        "files.toapis.com", "files.toapis.xyz", "files.toapis.cn", "files2.toapis.xyz",
    }


async def read_subtitles(url):
    if not _safe_output_url(url):
        raise ValueError("Invalid subtitle file URL")
    data = bytearray()
    async with httpx.AsyncClient(timeout=30) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_SUBTITLE_BYTES:
                    raise ValueError("Subtitle file exceeds limit")
    if b" --> " not in data:
        raise ValueError("The subtitle file does not contain any SRT cues")
    return bytes(data)
