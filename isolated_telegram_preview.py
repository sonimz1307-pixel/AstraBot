"""Read-only isolated Workshop preview for a single staging fixture account."""
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from time import time
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

PREFIX = "/staging/trends-preview"
COOKIE = "nabex_trends_preview"
CARDS = {
    "product-detail": ("Деталь товара", "product-detail.png"),
    "product-hero": ("Главный кадр товара", "product-hero.png"),
    "product-lifestyle": ("Товар в интерьере", "product-lifestyle.png"),
}
LOGIN = f"""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Мастерская трендов · Staging</title><main>
<h1>Мастерская трендов · Staging</h1>
<form method="post" action="{PREFIX}/login"><label>Временный код
<input type="password" name="code" maxlength="128" required></label>
<button>Войти</button></form></main></html>"""


def register(app, *, code_hash: str, expires_at: int, fixtures: Path):
    """Mount a preview backed only by local, already prepared A fixtures."""
    if len(code_hash) != 64 or not all(c in "0123456789abcdef" for c in code_hash):
        raise ValueError("A SHA-256 hash of a high-entropy staging code is required")
    fixtures = fixtures.resolve(strict=True)

    revoked = False

    def authorized(code):
        return bool(not revoked and code and len(code) <= 128 and time() < expires_at
                    and compare_digest(sha256(code.encode()).hexdigest(), code_hash))

    def html(body):
        return HTMLResponse(body, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    def catalog():
        links = "".join(f'<li><a href="{PREFIX}/scenario/{slug}">{label}</a></li>'
                        for slug, (label, _) in CARDS.items())
        return html('<!doctype html><html lang="ru"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<h1>Мастерская трендов · тестовый профиль A</h1>'
                    f'<p>Изолированные готовые примеры. Только просмотр.</p><ul>{links}</ul>')

    @app.get(PREFIX)
    async def index(request: Request):
        return catalog() if authorized(request.cookies.get(COOKIE)) else html(LOGIN)

    @app.post(PREFIX + "/login")
    async def login(request: Request):
        parts = bytearray()
        async for chunk in request.stream():
            parts.extend(chunk)
            if len(parts) > 512:
                raise HTTPException(413, "Request too large")
        fields = parse_qs(parts.decode(), max_num_fields=3)
        codes = fields.get("code", [])
        if len(codes) != 1 or not authorized(codes[0]):
            raise HTTPException(403, "Invalid or expired staging code")
        result = catalog()
        result.set_cookie(COOKIE, codes[0], max_age=max(0, int(expires_at - time())),
                          secure=True, httponly=True, samesite="lax", path=PREFIX)
        return result

    @app.post(PREFIX + "/revoke")
    async def revoke(request: Request):
        nonlocal revoked
        if not authorized(request.cookies.get(COOKIE)):
            raise HTTPException(403, "Staging session required")
        revoked = True
        result = html("<h1>Временный код отозван</h1>" + LOGIN)
        result.delete_cookie(COOKIE, path=PREFIX)
        return result

    @app.get(PREFIX + "/scenario/{slug}")
    async def scenario(slug: str, request: Request):
        if not authorized(request.cookies.get(COOKIE)):
            raise HTTPException(403, "Staging session required")
        if slug not in CARDS:
            raise HTTPException(404)
        label, _ = CARDS[slug]
        return html('<!doctype html><html lang="ru"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    f'<a href="{PREFIX}">Все сценарии</a><h1>{label}</h1>'
                    f'<img width="320" alt="{label}" src="{PREFIX}/preview/{slug}">'
                    f'<form method="post" action="{PREFIX}/revoke"><button>Отозвать временный код</button></form>')

    @app.get(PREFIX + "/preview/{slug}")
    async def preview(slug: str, request: Request):
        if not authorized(request.cookies.get(COOKIE)):
            raise HTTPException(403, "Staging session required")
        if slug not in CARDS:
            raise HTTPException(404)
        file = (fixtures / CARDS[slug][1]).resolve()
        if file.parent != fixtures or not file.is_file():
            raise HTTPException(404)
        return FileResponse(file, media_type="image/png", headers={"Cache-Control": "no-store"})
