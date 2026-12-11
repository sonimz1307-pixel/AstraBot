"""Kie Responses API for the ordinary GPT chat in Telegram and Workspace."""

from __future__ import annotations

import os
from collections.abc import Sequence
from io import BytesIO
from uuid import uuid4

import httpx
from PIL import Image, UnidentifiedImageError


KIE_GPT_MODEL = "gpt-6-2-sol"
KIE_GPT_TITLE = "GPT-6.2 Sol"
FILE_UPLOAD_URL = "https://kieai.redpandaai.co/api/file-stream-upload"


def _responses_url() -> str:
    """Build the KIE Responses endpoint from the configured API base."""
    base = (os.getenv("KIE_API_BASE") or "https://api.kie.ai").strip().rstrip("/")
    override = (os.getenv("KIE_GPT_RESPONSES_URL") or "").strip()
    return override or f"{base}/codex/v1/responses"


class KieGptChatError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    for name in ("KIE_API_KEY", "KIE_API_TOKEN", "KIE_AI_API_KEY", "KIE_TOKEN"):
        key = os.getenv(name, "").strip()
        if key:
            return {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    raise KieGptChatError("На сервере чата отсутствует API-ключ Kie.")


def _provider_error(code: object) -> KieGptChatError:
    messages = {
        "401": "Kie отклонил API-ключ чата.",
        "403": "У ключа Kie нет доступа к этой операции.",
        "402": "На балансе Kie недостаточно кредитов.",
        "429": "Kie временно ограничил число запросов. Попробуйте позже.",
    }
    return KieGptChatError(messages.get(str(code), "Kie не смог обработать запрос чата."))


async def _post(url: str, **kwargs) -> dict:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10)) as client:
            response = await client.post(url, headers=_headers(), **kwargs)
    except httpx.RequestError as exc:
        raise KieGptChatError("Не удалось дождаться ответа Kie. Попробуйте позже.") from exc
    if not response.is_success:
        raise _provider_error(response.status_code)
    try:
        body = response.json()
    except ValueError as exc:
        raise KieGptChatError("Kie вернул нечитаемый ответ.") from exc
    if not isinstance(body, dict):
        raise KieGptChatError("Kie вернул неожиданный формат ответа.")
    if str(body.get("code", 200)) not in {"0", "200"} or body.get("success") is False or body.get("error"):
        raise _provider_error(body.get("code"))
    data = body.get("data", body)
    if not isinstance(data, dict) or data.get("error"):
        raise KieGptChatError("Kie не смог обработать запрос чата.")
    return data


async def kie_gpt_image_url(raw: bytes, storage_url: str = "") -> str:
    """Use the URL produced by our storage, or upload the image to Kie's temporary storage."""
    if storage_url.startswith("https://"):
        return storage_url
    try:
        with Image.open(BytesIO(raw)) as image:
            ext = str(image.format or "").lower()
            mime = Image.MIME.get(image.format)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise KieGptChatError("Не удалось прочитать изображение. Пришлите его в PNG, JPEG или WebP.") from exc
    name = f"{uuid4().hex}.{ext or 'img'}"
    data = await _post(
        FILE_UPLOAD_URL,
        data={"uploadPath": "chat/images", "fileName": name},
        files={"file": (name, raw, mime or "application/octet-stream")},
    )
    url = data.get("downloadUrl") or data.get("fileUrl")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise KieGptChatError("Kie не вернул ссылку на изображение.")
    return url


async def kie_gpt_chat_answer(
    *,
    user_text: str,
    system_prompt: str,
    history: Sequence[dict[str, str]],
    max_tokens: int,
    image_urls: Sequence[str] = (),
) -> str:
    messages = [
        {"role": turn["role"], "content": turn["content"]}
        for turn in history
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant")
        and isinstance(turn.get("content"), str) and turn["content"].strip()
    ]
    content = [{"type": "input_text", "text": user_text}]
    content.extend({"type": "input_image", "image_url": url} for url in image_urls)
    messages.append({"role": "user", "content": content})
    result = await _post(_responses_url(), json={
        "model": KIE_GPT_MODEL,
        "instructions": system_prompt,
        "input": messages,
        "reasoning": {"effort": "low"},
        "max_output_tokens": max_tokens,
        "stream": False,
    })
    status = result.get("status")
    if status not in (None, "completed", "incomplete"):
        raise KieGptChatError("Kie не завершил ответ. Попробуйте позже.")
    parts = []
    for item in result.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message" or item.get("role") != "assistant":
            continue
        for block in item.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "output_text":
                value = block.get("text")
            elif block.get("type") == "refusal":
                value = block.get("refusal")
            else:
                continue
            if isinstance(value, str) and value.strip():
                parts.append(value)
    answer = "\n".join(parts).strip()
    if not answer:
        raise KieGptChatError("Kie вернул ответ без текста. Попробуйте сократить запрос.")
    if status == "incomplete":
        answer += "\n\nОтвет прерван. Можно попросить продолжить."
    return answer
