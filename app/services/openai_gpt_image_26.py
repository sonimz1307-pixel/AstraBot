"""Official OpenAI GPT Image 2.6 adapter.

The API key is read only on the server. This module never logs prompts, images,
or credentials. Billing/refunds remain owned by the existing AstraBot layer.
"""
from __future__ import annotations

import base64
import os
from typing import Any, Sequence

import httpx

MODELS = {
    "gpt-image-2.6-flare": "flare",
    "gpt-image-2.6-sunburst": "sunburst",
}
API_BASE = "https://api.openai.com/v1"
MAX_REFERENCE_IMAGES = 16
MAX_IMAGE_BYTES = 20 * 1024 * 1024
ALLOWED_QUALITIES = {"auto", "low", "medium", "high", "xhigh", "max"}
ALLOWED_COMPLEXITIES = {"low", "medium", "high"}
ALLOWED_BACKGROUNDS = {"auto", "opaque", "transparent"}
ALLOWED_FORMATS = {"png", "webp", "jpeg", "gif", "svg"}


class OpenAIGPTImageError(RuntimeError):
    pass


def normalize_model(value: Any) -> str:
    model = str(value or "").strip().lower()
    if model not in MODELS:
        raise ValueError("Unsupported GPT Image 2.6 model")
    return model


def size_for_aspect_ratio(value: Any) -> str:
    ratio = str(value or "1:1").strip().lower()
    sizes = {
        "1:1": "1024x1024",
        "4:5": "1024x1280",
        "3:4": "1024x1360",
        "4:3": "1360x1024",
        "16:9": "1792x1024",
        "9:16": "1024x1792",
        "21:9": "2048x880",
        "match_input_image": "auto",
        "auto": "auto",
    }
    return sizes.get(ratio, "1024x1024")


def defaults_for_model(model: Any) -> dict[str, str]:
    selected = normalize_model(model)
    if selected.endswith("-flare"):
        return {"quality": "auto", "complexity": "high"}
    return {"quality": "auto", "complexity": "high"}


def _validate_options(model, quality, complexity, background, output_format):
    selected = normalize_model(model)
    defaults = defaults_for_model(selected)
    quality = str(quality or defaults["quality"]).lower()
    complexity = str(complexity or defaults["complexity"]).lower()
    background = str(background or "opaque").lower()
    output_format = str(output_format or "png").lower()
    if quality not in ALLOWED_QUALITIES:
        raise ValueError("Unsupported image quality")
    if complexity not in ALLOWED_COMPLEXITIES:
        raise ValueError("Unsupported image complexity")
    if background not in ALLOWED_BACKGROUNDS:
        raise ValueError("Unsupported image background")
    if output_format not in ALLOWED_FORMATS:
        raise ValueError("Unsupported image output format")
    if background == "transparent" and output_format not in {"png", "webp"}:
        raise ValueError("Transparent background requires PNG or WebP")
    return selected, quality, complexity, background, output_format


async def generate_or_edit(
    prompt: str,
    *,
    model: str,
    aspect_ratio: str = "1:1",
    source_images: Sequence[tuple[bytes, str, str]] = (),
    quality: str | None = None,
    complexity: str | None = None,
    background: str = "opaque",
    output_format: str = "png",
    safety_identifier: str | None = None,
    api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bytes, str, dict]:
    """Return (image bytes, extension, usage metadata).

    source_images entries are (bytes, filename, mime_type). A non-empty list
    selects /images/edits; an empty list selects /images/generations.
    """
    prompt = str(prompt or "").strip()
    if not prompt or len(prompt) > 32000:
        raise ValueError("Prompt must contain 1–32000 characters")
    selected, quality, complexity, background, output_format = _validate_options(
        model, quality, complexity, background, output_format
    )
    refs = list(source_images or ())
    if len(refs) > MAX_REFERENCE_IMAGES:
        raise ValueError("At most 16 reference images are supported")
    for item in refs:
        if len(item) != 3 or not isinstance(item[0], (bytes, bytearray)) or not item[0]:
            raise ValueError("Invalid reference image")
        if len(item[0]) > MAX_IMAGE_BYTES:
            raise ValueError("Reference image exceeds 20 MB")
        if item[2] not in {"image/png", "image/jpeg", "image/webp"}:
            raise ValueError("Reference images must be PNG, JPEG or WebP")
    key = str(api_key or os.getenv("OPENAI_API_KEY") or "").strip()
    if not key:
        raise OpenAIGPTImageError("OPENAI_API_KEY is not configured")

    fields = {
        "model": selected,
        "prompt": prompt,
        "size": size_for_aspect_ratio(aspect_ratio),
        "quality": quality,
        "complexity": complexity,
        "background": background,
        "output_format": output_format,
        "n": "1",
    }
    safety = str(os.getenv("OPENAI_SAFETY_IDENTIFIER") or "").strip()
    if safety:
        fields["safety_identifier"] = safety[:128]
    timeout = httpx.Timeout(180.0, connect=20.0)
    async with httpx.AsyncClient(
        base_url=API_BASE, timeout=timeout, transport=transport
    ) as client:
        try:
            headers = {"Authorization": f"Bearer {key}"}
            if refs:
                files = [
                    ("image[]", (str(name or f"reference_{i}.png"), bytes(data), mime))
                    for i, (data, name, mime) in enumerate(refs, 1)
                ]
                response = await client.post(
                    "/images/edits", headers=headers, data=fields, files=files
                )
            else:
                response = await client.post(
                    "/images/generations", headers=headers, json={
                        **fields, "n": 1
                    }
                )
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            try:
                detail = exc.response.json().get("error", {}).get("message", "")
            except Exception:
                detail = ""
            raise OpenAIGPTImageError(
                f"OpenAI image request failed ({status}): {str(detail)[:300]}"
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            raise OpenAIGPTImageError("OpenAI image request failed") from exc

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise OpenAIGPTImageError("OpenAI returned no image data")
    encoded = data[0].get("b64_json")
    if not encoded:
        raise OpenAIGPTImageError("OpenAI response did not contain image bytes")
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
    except Exception:
        raise OpenAIGPTImageError("OpenAI returned invalid image data") from None
    if not image_bytes:
        raise OpenAIGPTImageError("OpenAI returned an empty image")
    usage = payload.get("usage") if isinstance(payload, dict) else None
    return image_bytes, output_format, usage if isinstance(usage, dict) else {}
