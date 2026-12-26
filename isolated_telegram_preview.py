"""Read-only staging catalog of bundled Workshop cards."""
from pathlib import Path
import re

from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.requests import Request

PREFIX = "/staging/trends-preview"
CARDS = {
    "osoat": ("Осоат", "osoat-cover.png", "image/png", "osoat.mp4"),
    "panda-high-five": ("Панда дает Пять", "panda-cover.webp", "image/webp", "panda-high-five.mp4"),
}


def register(app, *, fixtures: Path):
    fixtures = fixtures.resolve(strict=True)

    def html(body):
        return HTMLResponse(
            '<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="color-scheme" content="light dark">'
            f'<title>Мастерская трендов · Staging</title><main>{body}</main></html>',
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def card(slug):
        if slug not in CARDS:
            raise HTTPException(404)
        return CARDS[slug]

    @app.get(PREFIX)
    async def index():
        links = "".join(f'<li><a href="{PREFIX}/scenario/{slug}">{label}</a></li>'
                        for slug, (label, _, _, _) in CARDS.items())
        return html('<h1>Мастерская трендов · Staging</h1>'
                    f'<p>Готовые примеры для просмотра.</p><ul>{links}</ul>')

    @app.get(PREFIX + "/scenario/{slug}")
    async def scenario(slug: str):
        label, _, _, _ = card(slug)
        return html(f'<a href="{PREFIX}">Все сценарии</a><h1>{label}</h1>'
                    f'<video controls playsinline preload="metadata" width="320" style="max-width:100%" '
                    f'aria-label="{label}" poster="{PREFIX}/preview/{slug}">'
                    f'<source src="{PREFIX}/video/{slug}" type="video/mp4"></video>')

    def asset(filename):
        file = (fixtures / filename).resolve()
        if file.parent != fixtures or not file.is_file():
            raise HTTPException(404)
        return file

    @app.get(PREFIX + "/preview/{slug}")
    async def preview(slug: str):
        _, filename, media_type, _ = card(slug)
        return FileResponse(asset(filename), media_type=media_type, headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/video/{slug}")
    async def video(slug: str, request: Request):
        _, _, _, filename = card(slug)
        file = asset(filename)
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        range_header = request.headers.get("range")
        if range_header is None:
            return FileResponse(file, media_type="video/mp4", headers=headers)

        size = file.stat().st_size
        match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", range_header)
        if match is None or not any(match.groups()):
            return FileResponse(file, media_type="video/mp4", headers=headers)

        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        else:
            start = max(0, size - int(last))
            end = size - 1

        if start > end:
            headers["Content-Range"] = f"bytes */{size}"
            return Response(status_code=416, headers=headers)

        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        with file.open("rb") as stream:
            stream.seek(start)
            data = stream.read(end - start + 1)
        return Response(data, status_code=206, media_type="video/mp4", headers=headers)
