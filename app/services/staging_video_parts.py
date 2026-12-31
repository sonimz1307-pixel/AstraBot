"""Store and serve large MAGI MP4 exports on the existing private staging bucket."""

import os
import re
from contextlib import suppress
from hmac import compare_digest, digest
from pathlib import Path
from time import time
from uuid import uuid4

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse

PART_SIZE = 32 * 1024 * 1024
SINGLE_OBJECT_LIMIT = 50_000_000
MAX_SIZE = 128 * 1024 * 1024
CHUNK_SIZE = 512 * 1024
PREFIX = "staging-magi-parts/"
STORAGE = "https://hdvxbqublximmgbmmybl.supabase.co"
API_SERVICE = "srv-d8m6vjjsq97s73a41fhg"
WORKER_SERVICE = "srv-d8md6pjtqb8s73bugts0"
DOWNLOAD_ROUTE = "/video/staging-magi-export"
DOWNLOAD_URL = "https://nabex-backend-stage.onrender.com/api/workspace" + DOWNLOAD_ROUTE
OBJECT_URL = STORAGE + "/storage/v1/object"
BUCKET = "workspace-videos"
KEY_PATTERN = re.compile(r"[0-9a-f]{32}")


def enabled():
    return (
        os.getenv("RENDER_SERVICE_ID") in {API_SERVICE, WORKER_SERVICE}
        and os.getenv("SUPABASE_URL", "").rstrip("/") == STORAGE
    )


def _credentials():
    return os.environ["SUPABASE_SERVICE_KEY"]


def _headers():
    key = _credentials()
    return {"Authorization": f"Bearer {key}", "apikey": key}


def _part(key, index):
    return f"{PREFIX}{key}/{index}.mp4"


def _chunks(file, remaining):
    while remaining:
        chunk = file.read(min(CHUNK_SIZE, remaining))
        if not chunk:
            raise OSError("Incomplete staging export")
        remaining -= len(chunk)
        yield chunk


def upload(local_path, size):
    if not enabled() or not SINGLE_OBJECT_LIMIT < size <= MAX_SIZE:
        raise ValueError("Staging MAGI export is outside the supported size range")
    key = uuid4().hex
    paths = []
    with Path(local_path).open("rb") as file, httpx.Client(timeout=180) as client:
        try:
            for index, offset in enumerate(range(0, size, PART_SIZE)):
                path = _part(key, index)
                paths.append(path)
                length = min(PART_SIZE, size - offset)
                response = client.post(
                    f"{OBJECT_URL}/{BUCKET}/{path}",
                    headers={
                        **_headers(), "Content-Type": "video/mp4", "Content-Length": str(length),
                    },
                    content=_chunks(file, length),
                )
                response.raise_for_status()
        except Exception:
            with suppress(httpx.HTTPError):
                client.request("DELETE", f"{OBJECT_URL}/{BUCKET}", headers=_headers(),
                               json={"prefixes": paths}).raise_for_status()
            raise
    return {
        "storage_path": f"{PREFIX}{key}/{size}",
        "file_size_bytes": size,
        "mime_type": "video/mp4",
        "public_url": None,
    }


def _signature(key, size, expires):
    payload = f"nabex/staging/magi-download/v1/{key}/{size}/{expires}".encode()
    return digest(_credentials().encode(), payload, "sha256").hex()


def signed_url(storage_path, expires_in):
    if not enabled() or not storage_path.startswith(PREFIX):
        return None
    key, _, size = storage_path.removeprefix(PREFIX).partition("/")
    if not KEY_PATTERN.fullmatch(key) or not size.isascii() or not size.isdigit() or len(size) > 9:
        return None
    size = int(size)
    expires = int(time()) + max(1, min(expires_in, 86400))
    token = _signature(key, size, expires)
    return f"{DOWNLOAD_URL}/{key}?size={size}&expires={expires}&token={token}"


def _bounds(range_header, size):
    if not range_header:
        return 0, size - 1
    match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", range_header)
    if match:
        first, last = match.groups()
        if first:
            start, end = int(first), min(int(last), size - 1) if last else size - 1
            if start <= end:
                return start, end
        elif last and int(last):
            return max(0, size - int(last)), size - 1
    raise HTTPException(416, headers={"Content-Range": f"bytes */{size}"})


async def _download_parts(key, start, end):
    async with httpx.AsyncClient(timeout=180) as client:
        for index in range(start // PART_SIZE, end // PART_SIZE + 1):
            offset = index * PART_SIZE
            skip = max(0, start - offset)
            remaining = min(PART_SIZE, end - offset + 1) - skip
            url = f"{OBJECT_URL}/authenticated/{BUCKET}/{_part(key, index)}"
            async with client.stream("GET", url, headers=_headers()) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(CHUNK_SIZE):
                    if skip >= len(chunk):
                        skip -= len(chunk)
                        continue
                    selected = chunk[skip:skip + remaining]
                    skip = 0
                    remaining -= len(selected)
                    yield selected
                    if not remaining:
                        break
                if remaining:
                    raise OSError("Incomplete staging export part")


async def download(request: Request, key: str, size: int, expires: int, token: str):
    if (
        not enabled() or os.getenv("RENDER_SERVICE_ID") != API_SERVICE
        or not KEY_PATTERN.fullmatch(key) or not SINGLE_OBJECT_LIMIT < size <= MAX_SIZE
        or not int(time()) < expires <= int(time()) + 86400
        or not re.fullmatch(r"[0-9a-f]{64}", token)
        or not compare_digest(token, _signature(key, size, expires))
    ):
        raise HTTPException(404)

    range_header = request.headers.get("range")
    start, end = _bounds(range_header, size)
    status = 206 if range_header else 200
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "Content-Disposition": 'attachment; filename="magi-4k.mp4"',
        "Content-Length": str(end - start + 1),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }
    if range_header:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if request.method == "HEAD":
        return Response(status_code=status, media_type="video/mp4", headers=headers)
    return StreamingResponse(
        _download_parts(key, start, end), status_code=status, media_type="video/mp4", headers=headers,
    )
