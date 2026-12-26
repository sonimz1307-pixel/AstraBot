"""Read-only staging catalog of bundled Workshop cards."""
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse

PREFIX = "/staging/trends-preview"
CARDS = {
    "osoat": ("Осоат", "osoat-cover.png", "image/png"),
    "panda-high-five": ("Панда дает Пять", "panda-cover.webp", "image/webp"),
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
                        for slug, (label, _, _) in CARDS.items())
        return html('<h1>Мастерская трендов · Staging</h1>'
                    f'<p>Готовые примеры для просмотра.</p><ul>{links}</ul>')

    @app.get(PREFIX + "/scenario/{slug}")
    async def scenario(slug: str):
        label, _, _ = card(slug)
        return html(f'<a href="{PREFIX}">Все сценарии</a><h1>{label}</h1>'
                    f'<img width="320" alt="{label}" src="{PREFIX}/preview/{slug}">')

    @app.get(PREFIX + "/preview/{slug}")
    async def preview(slug: str):
        _, filename, media_type = card(slug)
        file = (fixtures / filename).resolve()
        if file.parent != fixtures or not file.is_file():
            raise HTTPException(404)
        return FileResponse(file, media_type=media_type, headers={"Cache-Control": "no-store"})
