"""Read-only staging catalog of bundled Workshop cards."""
from pathlib import Path
from html import escape
import json
import re

from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.requests import Request

PREFIX = "/staging/trends-preview"
FILTERS = {"all": "Все", "photo": "Фото", "video": "Видео"}
PRODUCT_SLUG = "product-hero"
PRODUCT_PROMPT = "Размести товар на белом фоне. Сохрани форму, цвет и этикетку. Добавь мягкую тень."
CARDS = {
    "product-hero": ("Карточка товара на чистом фоне", "product-hero.png", "image/png", None),
    "osoat": ("Осоат", "osoat-cover.png", "image/png", "osoat.mp4"),
    "panda-high-five": ("Панда дает Пять", "panda-cover.webp", "image/webp", "panda-high-five.mp4"),
}

STYLE = """
    :root { font-family: system-ui, sans-serif; background: #131820; color: #f4f6fb; }
    body { margin: 0; }
    main { box-sizing: border-box; max-width: 720px; margin: auto; padding: 18px 16px 24px; }
    h1 { font-size: clamp(1.45rem, 6vw, 2rem); line-height: 1.15; margin: 14px 0 18px; }
    a { color: #aabfff; }
    a:focus-visible, button:focus-visible { outline: 3px solid #d7e0ff; outline-offset: 3px; }
    .filters { display: flex; flex-wrap: wrap; gap: 8px; }
    .filters a { display: inline-flex; align-items: center; min-height: 44px; padding: 0 16px;
                 border-radius: 9px; background: #202938; color: #e3eaff; text-decoration: none; }
    .filters [aria-current="page"] { background: #b7c7ff; color: #15223c; font-weight: 600; }
    ul { list-style: none; padding: 0; display: grid; gap: 14px;
         grid-template-columns: repeat(auto-fit, minmax(min(100%, 225px), 1fr)); }
    .card { display: block; overflow: hidden; border-radius: 14px; background: #202938;
            color: inherit; text-decoration: none; }
    .card img { display: block; width: 100%; aspect-ratio: 16 / 10;
                object-fit: contain; background: #0d1117; }
    .card strong, .action { display: block; margin: 12px; }
    .back { display: inline-flex; align-items: center; min-height: 44px; }
    .action, button { box-sizing: border-box; border: 0; border-radius: 9px; min-height: 44px;
                       padding: 11px 14px; background: #b7c7ff; color: #15223c;
                       font: 600 1rem system-ui, sans-serif; text-align: center; cursor: pointer; }
    button { width: 100%; margin-bottom: 12px; }
    .photo { display: block; width: 100%; height: auto; border-radius: 12px; }
    a.action { display: flex; align-items: center; justify-content: center; text-decoration: none; margin: 14px 0; }
    .prompt { background: #202938; padding: 16px; border-radius: 12px; line-height: 1.55; }
    details.prompt { margin-top: 16px; }
    details.prompt summary { cursor: pointer; font-weight: 600; padding: 6px 0; }
    .prompt-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .prompt-actions .action { width: auto; margin: 0; flex: 1 1 160px; }
    textarea { box-sizing: border-box; display: block; width: 100%; margin-top: 8px;
               padding: 12px; border: 1px solid #64718b; border-radius: 9px;
               background: #202938; color: inherit; font: inherit; resize: vertical; }
    video { display: block; width: 100%; max-height: 60vh; background: #0d1117; border-radius: 12px; }
"""

PLAYER = """
    const video = document.querySelector('video');
    const toggle = document.querySelector('#play');
    const status = document.querySelector('#play-status');
    toggle.addEventListener('click', async () => {
        if (!video.paused) {
            video.pause();
            return;
        }
        status.textContent = '';
        try {
            await video.play();
        } catch {
            status.textContent = 'Не удалось запустить ролик. Попробуйте ещё раз.';
        }
    });
    const sync = () => {
        toggle.textContent = video.paused ? 'Смотреть ролик' : 'Пауза';
    };
    video.addEventListener('play', sync);
    video.addEventListener('pause', sync);
    video.addEventListener('ended', sync);
"""

COPY_PROMPT = """
    document.querySelector('#copy-prompt').addEventListener('click', async () => {
        const status = document.querySelector('#copy-status');
        try {
            await navigator.clipboard.writeText(document.querySelector('#example-prompt').textContent);
            status.textContent = 'Промт скопирован.';
        } catch {
            status.textContent = 'Не удалось скопировать автоматически. Выделите и скопируйте текст вручную.';
        }
    });
"""


TELEGRAM_BACK = """
    const telegramBack = window.Telegram?.WebApp?.BackButton;
    const catalogLink = document.querySelector('a.back');

    if (telegramBack && catalogLink) {
        telegramBack.onClick(() => location.assign(catalogLink.href));
        window.addEventListener('pageshow', () => telegramBack.show());
        window.addEventListener('pagehide', () => telegramBack.hide());
    }
"""


CATALOG = """
    const list = document.querySelector('[data-catalog-filter]');
    const key = 'nabex-workshop-scroll:' + list.dataset.catalogFilter;
    const save = () => {
        try {
            sessionStorage.setItem(key, String(window.scrollY));
        } catch {
            // Navigation still works when the WebView disables session storage.
        }
    };

    list.addEventListener('click', (event) => {
        if (event.target.closest('a.card')) save();
    });
    window.addEventListener('pagehide', save);
    window.addEventListener('pageshow', (event) => {
        if (event.persisted || !new URLSearchParams(location.search).has('return')) return;
        try {
            const offset = Number(sessionStorage.getItem(key));
            if (Number.isFinite(offset) && offset > 0) {
                requestAnimationFrame(() => window.scrollTo(0, offset));
            }
        } catch {
            // The catalog remains available without scroll persistence.
        }
    });
"""



def register(app, *, fixtures: Path):
    fixtures = fixtures.resolve(strict=True)
    ready_prompts = json.loads((fixtures / "ready-prompts.json").read_text(encoding="utf-8"))

    def prompt_block(slug, kind, prompt, inputs):
        return (
            '<details class="prompt"><summary>Показать промт</summary>'
            f'<p><strong>Что понадобится:</strong> {escape(inputs)}</p>'
            f'<p id="example-prompt">{escape(prompt)}</p>'
            '<div class="prompt-actions">'
            '<button class="action" id="copy-prompt" type="button">Скопировать промт</button>'
            f'<a class="action" href="{PREFIX}/editor/{slug}?kind={kind}">Изменить промт</a></div>'
            '<div id="copy-status" role="status"></div></details>'
            f'<script defer src="{PREFIX}/copy-prompt.js"></script>'
        )

    def html(body):
        return HTMLResponse(
            '<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="color-scheme" content="dark">'
            f'<link rel="stylesheet" href="{PREFIX}/catalog.css">'
            '<title>Мастерская трендов · Staging</title>'
            '<script defer src="https://telegram.org/js/telegram-web-app.js?65"></script>'
            f'<script defer src="{PREFIX}/telegram-back.js"></script><main>{body}</main></html>',
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def card(slug):
        if slug not in CARDS:
            raise HTTPException(404)
        return CARDS[slug]

    @app.get(PREFIX + "/catalog.css")
    async def stylesheet():
        return Response(STYLE, media_type="text/css", headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/player.js")
    async def player_script():
        return Response(PLAYER, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/copy-prompt.js")
    async def copy_prompt_script():
        return Response(COPY_PROMPT, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/telegram-back.js")
    async def telegram_back_script():
        return Response(TELEGRAM_BACK, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(PREFIX + "/catalog.js")
    async def catalog_script():
        return Response(CATALOG, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(PREFIX)
    async def index(kind: str = "all"):
        kind = kind if kind in FILTERS else "all"
        options = []
        for option, label in FILTERS.items():
            selected = ' aria-current="page"' if option == kind else ""
            options.append(f'<a href="{PREFIX}?kind={option}"{selected}>{label}</a>')

        links = "".join(
            f'<li><a class="card" href="{PREFIX}/scenario/{slug}?kind={kind}">'
            f'<img width="320" src="{PREFIX}/preview/{slug}" alt="">'
            f'<strong>{label}</strong><span class="action">{"Смотреть ролик" if video else "Смотреть фото"}</span></a></li>'
            for slug, (label, _, _, video) in CARDS.items()
            if kind == "all" or kind == ("video" if video else "photo")
        )
        if kind != "photo":
            links += "".join(
                f'<li><a class="card" href="{PREFIX}/scenario/{slug}?kind={kind}">'
                f'<strong>{escape(item["title"])}</strong><span class="action">Промт и материалы</span></a></li>'
                for slug, item in ready_prompts.items()
            )
        return html(
            '<h1>Мастерская трендов · Staging</h1>'
            f'<nav class="filters" aria-label="Тип карточек">{"".join(options)}</nav>'
            f'<ul data-catalog-filter="{kind}">{links}</ul>'
            f'<script defer src="{PREFIX}/catalog.js"></script>'
        )

    @app.get(PREFIX + "/scenario/{slug}")
    async def scenario(slug: str, kind: str = "all"):
        kind = kind if kind in FILTERS else "all"
        if slug in ready_prompts:
            item = ready_prompts[slug]
            return html(
                f'<a class="back" href="{PREFIX}?kind={kind}&amp;return=1">← В каталог</a>'
                f'<h1>{escape(item["title"])}</h1><p>{escape(item["description"])}</p>'
                '<p>Wan 3.0 · Видеопример ещё не добавлен.</p>'
                + prompt_block(slug, kind, item["prompt"], ", ".join(item["inputs"]))
            )
        label, _, _, video_filename = card(slug)
        header = f'<a class="back" href="{PREFIX}?kind={kind}&amp;return=1">← В каталог</a><h1>{label}</h1>'
        if video_filename is None:
            photo = f'<img class="photo" width="320" src="{PREFIX}/preview/{slug}" alt="{label}">'
            if slug != PRODUCT_SLUG:
                return html(header + photo)
            return html(header + photo + prompt_block(slug, kind, PRODUCT_PROMPT, "одно фото товара"))
        return html(
            header +
            '<button id="play" type="button" aria-controls="preview-video">Смотреть ролик</button>'
            f'<video id="preview-video" width="320" controls playsinline preload="metadata" '
            f'aria-label="{label}" poster="{PREFIX}/preview/{slug}">'
            f'<source src="{PREFIX}/video/{slug}" type="video/mp4"></video>'
            f'<div id="play-status" role="status"></div><script defer src="{PREFIX}/player.js"></script>'
        )

    @app.get(PREFIX + "/prompts")
    async def prompts(kind: str = "all"):
        kind = kind if kind in FILTERS else "all"
        label, _, _, _ = card(PRODUCT_SLUG)
        video_prompts = "".join(
            f'<article><h2>{escape(item["title"])}</h2><p class="prompt">{escape(item["prompt"])}</p>'
            f'<a class="action" href="{PREFIX}/scenario/{slug}?kind=video">Открыть сценарий</a></article>'
            for slug, item in ready_prompts.items()
        )
        return html(
            f'<a class="back" href="{PREFIX}?kind={kind}">← В каталог</a>'
            f'<h1>Готовые промты</h1><article><h2>{label}</h2><p class="prompt">{escape(PRODUCT_PROMPT)}</p>'
            f'<a class="action" href="{PREFIX}/scenario/{PRODUCT_SLUG}?kind={kind}">Посмотреть результат</a></article>'
            + video_prompts
        )

    @app.get(PREFIX + "/editor/{slug}")
    async def editor(slug: str, kind: str = "all"):
        kind = kind if kind in FILTERS else "all"
        if slug == PRODUCT_SLUG:
            label, _, _, _ = card(slug)
            prompt = PRODUCT_PROMPT
        elif slug in ready_prompts:
            label, prompt = ready_prompts[slug]["title"], ready_prompts[slug]["prompt"]
        else:
            raise HTTPException(404)
        return html(
            f'<a class="back" href="{PREFIX}/scenario/{slug}?kind={kind}">← К карточке тренда</a>'
            f'<h1>Редактор промта</h1><p>{escape(label)}</p><label for="product-prompt">Промт</label>'
            f'<textarea id="product-prompt" rows="5">{escape(prompt)}</textarea>'
        )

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
        if filename is None:
            raise HTTPException(404)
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
