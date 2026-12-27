"""Read-only author review on the isolated Render staging service."""

import hashlib
import hmac
import os
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from seedance_kie import seedance_kie_tokens_for_duration


router = APIRouter()
STORAGE_ORIGIN = "https://hdvxbqublximmgbmmybl.supabase.co"
SITE_ORIGIN = "https://nabex-backend-stage.onrender.com"
ASSET_DIR = Path(__file__).with_name("workshop_editor_static")
TREND_ID = "5b2845d9-d9fe-47c7-9178-7c090edb11a2"
VERSION_ID = "083c920c-4e86-454f-b7ae-69f3c2a9eae4"
OWNER_ID = 990000000001
COOKIE = "__Host-nabex-workshop-review"
EDITOR_URL = f"/trends?edit={TREND_ID}"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
ASSET_TYPES = {"cover": "image/png", "preview": "video/mp4"}
PUBLIC_FIELDS = (
    "id", "slug", "type", "title", "description", "category", "tags",
    "featured", "views_count", "likes_count", "successful_runs",
)


def review_authorized(token: str) -> bool:
    digest = os.getenv("WORKSHOP_STAGING_REVIEW_TOKEN_SHA256", "")
    return (
        len(digest) == 64
        and 32 <= len(token) <= 128
        and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), digest)
    )


def require_review(request: Request):
    if not review_authorized(request.cookies.get(COOKIE, "")):
        raise HTTPException(401, "Войдите в редактор staging", headers=PRIVATE)


async def upstream(method: str, path: str, *, headers=None, **kwargs):
    key = os.getenv("KLING45_STAGING_SUPABASE_SERVICE_KEY")
    if not key:
        raise HTTPException(503, "Хранилище staging недоступно")
    try:
        async with httpx.AsyncClient(base_url=STORAGE_ORIGIN, timeout=10.0) as client:
            response = await client.request(
                method, path, headers={"apikey": key, "Authorization": f"Bearer {key}", **(headers or {})},
                **kwargs,
            )
    except httpx.HTTPError:
        raise HTTPException(503, "Хранилище staging недоступно") from None
    if response.status_code not in (200, 206, 416):
        raise HTTPException(503, "Хранилище staging недоступно")
    return response


async def records(table: str, fields: str, **filters):
    return (await upstream("GET", f"/rest/v1/{table}", params={"select": fields, **filters})).json()


def draft_price(recipe: dict, markup: int) -> dict | None:
    # Read only the saved first-frame recipe. No model or price is accepted from the client.
    settings = recipe.get("settings") or {}
    if recipe.get("mode") != "image_to_video" or settings != {
        "resolution": "720p", "duration": 5, "aspect_ratio": "9:16",
    }:
        return None
    base = seedance_kie_tokens_for_duration(
        "seedance-kie-720p", settings["duration"], input_video_duration_sec=0,
    )
    return {"base_tokens": base, "markup_tokens": markup, "total_tokens": base + markup}


async def draft():
    cards = await records(
        "trends", "id,title,description,type,status,draft_version_id,video_cover_asset_id,creator_markup_tokens",
        id=f"eq.{TREND_ID}", creator_id=f"eq.{OWNER_ID}", status="eq.draft", deleted_at="is.null",
        draft_version_id=f"eq.{VERSION_ID}", current_version_id="is.null", published_at="is.null",
    )
    versions = await records(
        "trend_versions", "id,model_key,status,preview_asset_id,recipe_json",
        id=f"eq.{VERSION_ID}", trend_id=f"eq.{TREND_ID}", status="eq.draft",
        model_key="eq.seedance20_preview_only",
    ) if cards else []
    if not versions:
        raise HTTPException(404, "Черновик не найден", headers=PRIVATE)
    card, version = cards[0], dict(versions[0])
    price = draft_price(version.pop("recipe_json"), card["creator_markup_tokens"])
    return {
        **card, "version": version, "preview_only": True, "generation_allowed": False,
        "price": price,
        "cover_url": f"/api/trends/assets/{card['video_cover_asset_id']}",
        "preview_url": f"/api/trends/assets/{version['preview_asset_id']}",
    }


@router.get("/staging/workshop/login", response_class=HTMLResponse)
def login_page():
    return HTMLResponse(
        '<!doctype html><html lang="ru"><meta charset="utf-8">'
        '<meta name="robots" content="noindex,nofollow">'
        '<title>Редактор Nabex Staging</title><h1>Редактор Nabex Staging</h1>'
        '<form method="post"><label>Код доступа <input type="password" name="token" '
        'required maxlength="128" autocomplete="off"></label> <button>Войти</button></form>',
        headers=PRIVATE,
    )


@router.post("/staging/workshop/login")
def login(request: Request, token: str = Form()):
    if request.headers.get("origin") != SITE_ORIGIN or not review_authorized(token):
        raise HTTPException(401, "Неверный код доступа", headers=PRIVATE)
    response = RedirectResponse(EDITOR_URL, 303, headers=PRIVATE)
    response.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", max_age=3600)
    return response


@router.get("/trends")
@router.get("/trends.html")
def workshop_page():
    return FileResponse(ASSET_DIR / "trends.html", headers={"X-Robots-Tag": "noindex, nofollow"})


@router.get("/trends.js")
@router.get("/trends.css")
@router.get("/trends-media.js")
@router.get("/trends-catalog-video.js")
@router.get("/trends-telegram-nav.js")
@router.get("/favicon.png")
def workshop_static(request: Request):
    return FileResponse(ASSET_DIR / request.url.path[1:])


@router.get("/api/trends/config")
def config():
    return {"marketplace_enabled": True, "creation_enabled": False, "generation_enabled": False,
            "rewards_enabled": False, "payouts_enabled": False}


@router.get("/api/trends")
async def catalog(
    type: str = "", sort: str = "trending", q: str = Query("", max_length=120),
    category: str = Query("", max_length=120), cursor: int = Query(0, ge=0, le=1000),
    limit: int = Query(24, ge=1, le=48),
):
    sorts = {"newest": "new", "most_liked": "loved", "favorites": "loved", "nabex": "featured"}
    result = await upstream("POST", "/rest/v1/rpc/nabex_trend_catalog", json={
        "p_media_type": type if type in {"photo", "video"} else "", "p_sort": sorts.get(sort, sort),
        "p_query": q, "p_category": category, "p_offset": cursor, "p_limit": limit,
    })
    rows = result.json()
    items = [
        {**{field: row.get(field) for field in PUBLIC_FIELDS}, "generation_allowed": False}
        for row in rows if row.get("status") == "published" and row["id"] != TREND_ID
    ]
    return {"items": items, "next_cursor": cursor + limit if len(rows) == limit else None}


@router.get("/api/workspace/me", dependencies=[Depends(require_review)])
def author_session(response: Response):
    response.headers.update(PRIVATE)
    return {"user": {"telegram_user_id": OWNER_ID}}


@router.get("/api/trends/models", dependencies=[Depends(require_review)])
def models(response: Response):
    response.headers.update(PRIVATE)
    return {"items": []}


@router.get("/api/creator/trends", dependencies=[Depends(require_review)])
async def own_trends(response: Response):
    response.headers.update(PRIVATE)
    return {"items": [await draft()]}


@router.get("/api/creator/trends/{trend_id}", dependencies=[Depends(require_review)])
async def own_trend(trend_id: UUID, response: Response):
    if str(trend_id) != TREND_ID:
        raise HTTPException(404, "Черновик не найден", headers=PRIVATE)
    response.headers.update(PRIVATE)
    return await draft()


@router.get("/api/trends/assets/{asset_id}", dependencies=[Depends(require_review)])
async def media(asset_id: UUID, request: Request):
    card = await draft()
    media_ids = {"cover": card["video_cover_asset_id"], "preview": card["version"]["preview_asset_id"]}
    kind = next((kind for kind, value in media_ids.items() if value == str(asset_id)), None)
    if kind is None:
        raise HTTPException(404, "Файл не найден", headers=PRIVATE)
    found = await records(
        "trend_assets", "storage_key,size_bytes", id=f"eq.{asset_id}", kind=f"eq.{kind}",
        owner_id=f"eq.{OWNER_ID}", trend_id=f"eq.{TREND_ID}", trend_version_id=f"eq.{VERSION_ID}",
        bucket="eq.trend-public", content_type=f"eq.{ASSET_TYPES[kind]}", deleted_at="is.null",
    )
    if not found or not 0 < found[0]["size_bytes"] <= 5 * 1024 * 1024:
        raise HTTPException(404, "Файл не найден", headers=PRIVATE)
    key = found[0]["storage_key"]
    filename = key.removeprefix(f"trends/{TREND_ID}/versions/{VERSION_ID}/")
    if filename == key or "/" in filename or filename in ("", ".", ".."):
        raise HTTPException(404, "Файл не найден", headers=PRIVATE)
    result = await upstream(
        "GET", f"/storage/v1/object/authenticated/trend-public/{quote(key)}",
        headers={"Range": request.headers["range"]} if "range" in request.headers else {},
    )
    headers = {name: result.headers[name] for name in ("accept-ranges", "content-range") if name in result.headers}
    return Response(result.content, result.status_code, {**headers, **PRIVATE}, media_type=ASSET_TYPES[kind])
