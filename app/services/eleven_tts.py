import asyncio
import json
import logging
import time

import httpx


logger = logging.getLogger(__name__)

# These IDs are shown in the KIE ElevenLabs voice catalog. The old
# direct-ElevenLabs library IDs cannot be assumed to work with KIE.
KIE_TTS_MALE_VOICES = (
    {"voice_id": "nPczCjzI2devNBz1zQrb", "name": "Брайан"},
    {"voice_id": "pNInz6obpgDQGcFmaJgB", "name": "Адам"},
    {"voice_id": "onwK4e9ZLuTAKqWW03F9", "name": "Дэниел"},
    {"voice_id": "CwhRBWXzGAHq8TQ4Fs17", "name": "Роджер"},
)
KIE_TTS_FEMALE_VOICES = (
    {"voice_id": "EXAVITQu4vr4xnSDxMaL", "name": "Сара"},
    {"voice_id": "Xb7hH8MSUJpSbSDYk0k2", "name": "Алиса"},
    {"voice_id": "pFZP5JQG7iQjIQuC4Bku", "name": "Лили"},
)
KIE_TTS_VOICES = [*KIE_TTS_MALE_VOICES, *KIE_TTS_FEMALE_VOICES]
KIE_TTS_VOICE_IDS = frozenset(voice["voice_id"] for voice in KIE_TTS_VOICES)
KIE_TTS_VOICE_UNAVAILABLE = "Этот голос недоступен. Обновите список голосов и выберите доступный."
_CREATE_REJECTION_CODES = frozenset({"400", "401", "402", "403", "422", "433"})


class ElevenTTSTaskFailed(RuntimeError):
    """The provider confirmed that the request cannot produce a result."""


def _created_task_id(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    data = body.get("data") if isinstance(body, dict) else None
    task_id = data.get("taskId") if isinstance(data, dict) else None
    code = body.get("code") if isinstance(body, dict) else None
    # An accepted ID or a server failure leaves the outcome uncertain. Never refund those here.
    if not task_id and (
        str(response.status_code) in _CREATE_REJECTION_CODES
        or (response.is_success and str(code) in _CREATE_REJECTION_CODES)
    ):
        raise ElevenTTSTaskFailed("KIE отклонил запрос до создания озвучки.")
    response.raise_for_status()
    if str(code) != "200" or not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeError("KIE TTS submission not confirmed")
    return task_id


class ElevenTTS:
    def __init__(self, *, api_key: str):
        self.api_key = api_key

    async def tts(
        self,
        *,
        text: str,
        voice_id: str,
        model_id: str,
        output_format: str,
        language_code: str | None = None,
        voice_settings: dict | None = None,
        resume_task_id: str | None = None,
        on_task_id=None,
        callback_url: str | None = None,
    ):
        models = {
            "eleven_multilingual_v2": "elevenlabs/text-to-speech-multilingual-v2",
            "eleven_turbo_v2_5": "elevenlabs/text-to-speech-turbo-2-5",
        }
        task_id = (resume_task_id or "").strip()
        if not task_id and voice_id not in KIE_TTS_VOICE_IDS:
            raise ValueError(KIE_TTS_VOICE_UNAVAILABLE)
        if model_id not in models:
            raise ValueError("Unsupported TTS model")
        if output_format != "mp3_44100_128":
            raise ValueError("Unsupported TTS output format")

        if voice_id == "JBFqnCBsd6RMkjVDRZzb" and not resume_task_id:
            raise ValueError("Голос George недоступен. Выберите другой голос.")

        base = "https://api.kie.ai/api/v1/jobs"
        model = models[model_id]
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        settings = voice_settings or {}
        inputs = {
            "text": text,
            "voice": voice_id,
            "stability": settings.get("stability", 0.5),
            "similarity_boost": settings.get("similarity_boost", 0.75),
            "style": settings.get("style", 0),
            "speed": settings.get("speed", 1),
        }
        if model_id == "eleven_turbo_v2_5" and language_code:
            inputs["language_code"] = language_code

        async with httpx.AsyncClient(timeout=60) as client:
            if not task_id:
                payload = {"model": model, "input": inputs}
                if callback_url:
                    payload["callBackUrl"] = callback_url
                response = await client.post(
                    f"{base}/createTask",
                    headers=headers,
                    json=payload,
                )
                task_id = _created_task_id(response)

                if on_task_id is not None:
                    result = on_task_id(task_id)
                    if hasattr(result, "__await__"):
                        await result

            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                response = await client.get(
                    f"{base}/recordInfo",
                    headers=headers,
                    params={"taskId": task_id},
                )
                response.raise_for_status()
                status = response.json()
                if status.get("code") != 200:
                    raise RuntimeError("KIE TTS status unavailable")

                data = status.get("data") or {}
                state = data.get("state")

                if state == "success":
                    result = json.loads(data.get("resultJson") or "{}")
                    urls = result.get("resultUrls") or []
                    if not urls or not urls[0].startswith("https://"):
                        raise RuntimeError("KIE TTS result unavailable")

                    audio = await client.get(urls[0])
                    audio.raise_for_status()
                    if not audio.content:
                        raise RuntimeError("Empty TTS audio")
                    return audio.content

                if state == "fail":
                    code = str(data.get("failCode") or "")
                    if not (code.isascii() and code.isdigit() and len(code) <= 6):
                        code = "unknown"
                    logger.warning("KIE TTS task failed model=%s code=%s", model, code)
                    raise ElevenTTSTaskFailed("Провайдер не смог завершить озвучку.")

                await asyncio.sleep(3)

            raise RuntimeError("KIE TTS task pending; do not resubmit")
