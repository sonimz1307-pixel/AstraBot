"""Validate browser submissions before any billing or storage operations."""
from __future__ import annotations

import hashlib
import io
import uuid
from dataclasses import dataclass

from PIL import Image
from nano_banana_3_kie import build_payload
from nano_banana_3_pricing import verify_quote

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
FORMATS = {"PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg"),
           "WEBP": ("webp", "image/webp")}


@dataclass(frozen=True)
class Reference:
    raw: bytes
    digest: str
    ext: str
    mime: str

    def path(self, user_id: int, request_id: str, index: int) -> str:
        # Only verified bytes and server-normalized identifiers enter paths.
        return f"workspace_refs/{int(user_id)}/nano_banana_3/{uuid.UUID(request_id)}/{index}_{self.digest}.{self.ext}"


def validate_reference(raw: bytes, background: str) -> Reference:
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise ValueError("Invalid reference size")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            fmt = image.format
            if fmt not in FORMATS or (background != "auto" and fmt == "WEBP"):
                raise ValueError("Unsupported reference format for selected background")
            if image.width * image.height > 64_000_000 or getattr(image, "n_frames", 1) != 1:
                raise ValueError("Reference must be a static image of at most 64 megapixels")
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except Exception as exc:
        raise ValueError("Invalid or unsupported reference image") from exc
    ext, mime = FORMATS[fmt]
    return Reference(raw, hashlib.sha256(raw).hexdigest(), ext, mime)


async def parse_request(form, env=None) -> tuple[dict, list[Reference]]:
    if form.get("model") != "nano-banana-3":
        raise ValueError("Unsupported model")
    request_id = str(uuid.UUID(str(form.get("request_id") or "")))
    mode = str(form.get("mode") or "")
    files = form.getlist("source_image")
    if len(files) > 14 or any(not callable(getattr(f, "read", None)) for f in files):
        raise ValueError("At most 14 reference files")
    if bool(files) != (mode == "image_to_image"):
        raise ValueError("Reference files require image_to_image mode")
    # Validate all options and the quote before reading or uploading files.
    payload = build_payload(str(form.get("prompt") or ""), mode=mode,
        source_image_urls=["https://reference.invalid/" + str(i) for i in range(len(files))],
        resolution=str(form.get("resolution") or "1K"),
        aspect_ratio=str(form.get("aspect_ratio") or "auto"),
        background=str(form.get("background") or "auto"),
        output_format=str(form.get("output_format") or "png"))
    settings = payload["input"]
    expected = str(form.get("expected_tokens") or "")
    verify_quote(settings["resolution"], expected, env)
    references = []
    remaining = MAX_TOTAL_BYTES
    for f in files:
        raw = await f.read(min(MAX_FILE_BYTES, remaining) + 1)
        if len(raw) > remaining:
            raise ValueError("Total reference size exceeds 100 MB")
        ref = validate_reference(raw, settings["background"])
        remaining -= len(raw)
        references.append(ref)
    return {
        "request_id": request_id, "expected_tokens": expected, "mode": mode,
        "prompt": settings["prompt"], "resolution": settings["resolution"],
        "aspect_ratio": settings["aspect_ratio"], "background": settings["background"],
        "output_format": settings["output_format"],
    }, references
