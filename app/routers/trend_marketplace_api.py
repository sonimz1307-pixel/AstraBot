"""Web-first Trend Workshop, with strict public projections and cookie CSRF checks."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import perf_counter
from urllib.parse import urlparse
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.routing import APIRoute

from app.services import trend_service as svc
from app.services import trend_finance as finance
from app.services import trend_assets as assets
from app.services import trend_media
from app.services.admin_auth import require_admin_request
from app.services.workspace_auth import get_current_workspace_user, get_optional_workspace_user


LOG = logging.getLogger(__name__)


def _workshop_timing(request: Request, operation: str, start: float, status: int) -> str:
    surface = (
        request.headers.get("X-Nabex-Workshop-Surface") if operation == "catalog"
        else request.query_params.get("workshop_surface")
    )
    if surface not in {"web", "telegram"}:
        surface = "unknown"
    duration_ms = (perf_counter() - start) * 1000
    wait_ms = getattr(request.state, "thumbnail_wait_ms", 0.0)
    attempts = getattr(request.state, "thumbnail_attempts", 0)
    LOG.info(
        "Workshop timing operation=%s surface=%s status=%d duration_ms=%.1f queue_wait_ms=%.1f queue_attempts=%d",
        operation, surface, status, duration_ms, wait_ms, attempts,
    )
    timing = f"workshop_{operation};dur={duration_ms:.1f}"
    if operation == "thumbnail":
        timing += f", workshop_thumbnail_queue;dur={wait_ms:.1f}"
    return timing


class TrendRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request: Request):
            try:
                response = await original(request)
                if workshop_is_closed():
                    response.headers["Cache-Control"] = "private, no-store"
                return response
            except svc.TrendError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            except assets.TrendAssetError as exc:
                raise HTTPException(400, "Не удалось принять файл. Проверьте его формат, размер и доступ к тренду.") from exc
            except HTTPException:
                raise
            except Exception as exc:
                # RPC messages are mapped to safe user-facing errors. No stack,
                # SQL detail, private recipe, provider payload or secret URL.
                codes = {
                    "INSUFFICIENT_BALANCE": (402, "Недостаточно токенов."),
                    "Insufficient balance": (402, "Недостаточно токенов."),
                    "TREND_INSUFFICIENT_CASH": (402, "Для авторской наценки нужны токены, купленные за деньги. Бонусные токены не подходят."),
                    "TREND_CASH_BACKED_TOKENS_REQUIRED": (402, "Для авторской наценки нужны токены, купленные за деньги. Бонусные токены не подходят."),
                    "TREND_PRICE_CHANGED": (409, "Цена изменилась. Обновите расчёт."),
                    "TREND_FINANCIAL_CONFIG_CHANGED": (409, "Условия изменились. Обновите расчёт."),
                    "workshop_wan3_active_buyer_card": (409, "Этот тренд уже запущен. Проверьте историю в Nabex и дождитесь завершения задачи."),
                    "TREND_IDEMPOTENCY_CONFLICT": (409, "Ключ запуска уже использован для другой операции."),
                    "TREND_UNAVAILABLE": (409, "Этот тренд временно недоступен."),
                    "TREND_MODEL_DISABLED": (409, "Этот тренд временно недоступен."),
                    "TREND_VERSION_UNAVAILABLE": (409, "Рецепт изменился. Обновите страницу тренда."),
                    "TREND_MARKETPLACE_DISABLED": (404, "Мастерская трендов пока недоступна."),
                    "TREND_CREATOR_SUSPENDED": (409, "Запуски трендов этого автора временно приостановлены."),
                    "TREND_REWARDS_NOT_ENABLED_OR_BACKED": (409, "Тренды с авторской наценкой пока недоступны."),
                    "TREND_TEST_ALREADY_RUNNING": (409, "Тестовая генерация уже выполняется. Дождитесь её результата."),
                    "TREND_TEST_UNAVAILABLE": (409, "Тестовая генерация сейчас недоступна. Обновите состояние рецепта."),
                    "TREND_INPUT_": (400, "Проверьте файлы в обязательных слотах и загрузите их заново при необходимости."),
                    "TREND_UNKNOWN_INPUT_SLOT": (409, "Слоты рецепта изменились. Обновите страницу."),
                    "TREND_WALLET_FROZEN": (409, "Авторский баланс или выплаты временно приостановлены. Обратитесь в поддержку."),
                    "TREND_FORBIDDEN": (403, "Недостаточно прав."),
                    "PAYOUT": (409, "Выплата сейчас недоступна. Проверьте сумму, доступный баланс и статус выплат."),
                }
                for key, (status, message) in codes.items():
                    if key in str(exc):
                        raise HTTPException(status, message) from exc
                raise HTTPException(503, "Операция не завершена. Обновите страницу и проверьте её статус перед повтором.") from exc
        measured = {
            "/api/trends": "catalog",
            "/api/trends/media/{asset_id}": "thumbnail",
        }.get(self.path)
        if not measured or self.methods != {"GET"}:
            return handler

        async def timed_handler(request: Request):
            if measured == "thumbnail" and request.query_params.get("display") != "thumb":
                return await handler(request)
            started = perf_counter()
            try:
                response = await handler(request)
            except HTTPException as error:
                _workshop_timing(request, measured, started, error.status_code)
                raise
            except RequestValidationError:
                _workshop_timing(request, measured, started, 422)
                raise
            response.headers.append("Server-Timing", _workshop_timing(request, measured, started, response.status_code))
            return response

        return timed_handler


router = APIRouter(route_class=TrendRoute, tags=["trend-workshop"])
page_router = APIRouter(route_class=TrendRoute, include_in_schema=False)
ROOT = Path(__file__).resolve().parents[2] / "web_workspace_frontend"
ADMIN_ACTOR_ID = max(1, int(os.getenv("TREND_ADMIN_ACTOR_ID", "1")))


def mutation_guard(request: Request):
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    if request.headers.get("authorization", "").lower().startswith("bearer ") or request.headers.get("x-admin-token"):
        # Explicit credentials cannot be attached by an attacker-controlled form.
        return
    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer", "")
        parsed = urlparse(referer)
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else ""
    allowed = {f"{request.url.scheme}://{request.url.netloc}"}
    allowed.update(x.strip().rstrip("/") for x in os.getenv("WORKSPACE_ALLOWED_ORIGINS", "https://nabex.ru,https://www.nabex.ru").split(",") if x.strip())
    if not origin or origin.rstrip("/") not in allowed or origin == "null":
        raise HTTPException(403, "Недопустимый источник запроса.")


def admin(request: Request, x_admin_token: str | None = Header(None)):
    require_admin_request(request, x_admin_token)
    mutation_guard(request)
    return ADMIN_ACTOR_ID  # Verified single service-admin identity; never supplied by client.


def payload_object(payload):
    if not isinstance(payload, dict) or len(json.dumps(payload, ensure_ascii=False)) > 100000:
        raise svc.TrendError("Некорректный запрос.")
    return payload


def workshop_is_closed() -> bool:
    return "TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS" in os.environ


def require_workshop_admission(user: dict | None = Depends(get_optional_workspace_user)):
    if not workshop_is_closed():
        return
    account_id = str((user or {}).get("workspace_user_id") or (user or {}).get("telegram_user_id") or "")
    allowed = {value.strip() for value in os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"].split(",")}
    if not account_id.isdecimal() or account_id == "0" or account_id not in allowed:
        raise HTTPException(403, "Мастерская доступна участникам закрытой беты.")


_SEEDANCE_PILOT_ENV = "TREND_SEEDANCE_PILOT"
_WAN3_PILOT_ENV = "TREND_WAN3_PILOT"
_PHOTO_BUYER_RELEASE_ENV = "TREND_PHOTO_BUYER_RELEASE_ENABLED"
_PILOT_FLAGS = {_SEEDANCE_PILOT_ENV: "seedance25", _WAN3_PILOT_ENV: "wan3"}
_WAN3_SIGNED_IN_VERSIONS = {
    "2f5f2c11-6f38-4ae1-ba77-28a040833b8e": "5205fe43-4aec-49ec-aae4-a81d0f9eee00",
    "2a835a67-bdd3-4081-9e21-2a9e33d1c258": "981c7e4f-9865-46e5-a0a6-b7690e6c550a",
}
_WAN3_MEETING_RELEASE = {
    **_WAN3_SIGNED_IN_VERSIONS,
    "de426c14-c2d8-40d3-a6b3-8eed0bd59d16": "45fd7c42-8c89-4741-93cb-961e4887c1ee",
}


def workshop_generation_enabled() -> bool:
    value = os.getenv("TREND_GENERATION_ENABLED")
    # Closed previews and limited pilots require an explicit generation opt-in.
    if value is None and not workshop_is_closed() and not _PILOT_FLAGS.keys() & os.environ.keys():
        return True
    return (value or "").strip().lower() in {"1", "true", "on", "yes"}


def require_workshop_generation():
    if not workshop_generation_enabled():
        raise HTTPException(503, "Новые генерации в Мастерской временно отключены.")


def _pilot_scope(user: dict, *, single_author: bool = False):
    configured = _PILOT_FLAGS.keys() & os.environ.keys()
    if not configured:
        return None
    if len(configured) != 1:
        raise HTTPException(503, "Пилот Мастерской временно недоступен.")
    flag = configured.pop()
    raw = os.environ[flag]
    try:
        config = json.loads(raw)
        accounts = config["workspace_account_ids"]
        if not isinstance(accounts, list) or not accounts or any(
            not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value)
            for value in accounts
        ):
            raise ValueError("invalid pilot accounts")
        cards = config["cards"] if flag == _WAN3_PILOT_ENV else {config["trend_id"]: config["version_id"]}
        if not isinstance(cards, dict) or not cards:
            raise ValueError("invalid pilot cards")
        versions = {str(UUID(card)): str(UUID(version)) for card, version in cards.items()}
        if flag == _WAN3_PILOT_ENV and (
            len(accounts) != (1 if config.get("single_account") is True else 2)
            or len(set(accounts)) != len(accounts)
            or len(cards) != len(versions) or len(set(versions.values())) != len(versions)
            or (len(versions) != 2 and versions != _WAN3_MEETING_RELEASE)
        ):
            raise ValueError("Invalid Wan3 pilot audience or card versions")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(503, "Пилот Мастерской временно недоступен.") from exc
    if single_author and (flag != _WAN3_PILOT_ENV or config.get("single_account") is not True):
        raise HTTPException(403, "Авторские тестовые запуски в пилоте отключены.")
    account_id = str(user.get("workspace_user_id") or "")
    signed_in_release = (
        flag == _WAN3_PILOT_ENV and not single_author
        and versions in (_WAN3_SIGNED_IN_VERSIONS, _WAN3_MEETING_RELEASE)
    )
    if account_id not in accounts and not (signed_in_release and re.fullmatch(r"[1-9][0-9]*", account_id)):
        raise HTTPException(403, "Запуск доступен только участникам пилота Мастерской.")
    if signed_in_release and os.getenv("TREND_WAN3_MEETING_VERSION") == _WAN3_MEETING_RELEASE["de426c14-c2d8-40d3-a6b3-8eed0bd59d16"]:
        versions = _WAN3_MEETING_RELEASE
    return versions, _PILOT_FLAGS[flag]


def workshop_pilot(trend_id: str, user: dict) -> tuple[str, str] | None:
    if trend_id in svc.PHOTO_BUYER_RELEASE:
        if os.getenv(_PHOTO_BUYER_RELEASE_ENV) != "1":
            raise HTTPException(403, "Запуск фототренда пока закрыт.")
        if not re.fullmatch(r"[1-9][0-9]*", str(user.get("workspace_user_id") or "")):
            raise HTTPException(403, "Войдите в Nabex, чтобы создать фото.")
        pinned_version, _ = svc.PHOTO_BUYER_RELEASE[trend_id]
        return pinned_version, svc.PHOTO_BUYER_MODEL
    scope = _pilot_scope(user)
    if scope is None:
        return None
    versions, model = scope
    if trend_id not in versions:
        raise HTTPException(403, "Запуск доступен только участникам пилота Мастерской.")
    return versions[trend_id], model


def author_test_pin(trend_id: str, user: dict):
    require_workshop_generation()
    denied = HTTPException(403, "Авторский тест недоступен.")
    if _SEEDANCE_PILOT_ENV in os.environ:
        raise denied
    if _WAN3_PILOT_ENV not in os.environ:
        svc.require_creation()
        return None
    if _pilot_scope(user, single_author=True) is None:
        raise denied
    settings = svc.config(required=True)
    if not svc.draft_access(settings, user):
        raise denied
    owner = svc.uid(user)
    card = svc.entity_id(trend_id)
    pin = svc.private_test_version(settings, owner, card)
    trend = svc.get_trend(card, owner_id=owner)
    if (trend.get("draft_version_id") != pin or trend.get("current_version_id")
            or trend.get("status") != "test_required" or trend.get("creator_markup_tokens") != 0):
        raise denied
    version = svc.version_for(trend, creator=True)
    svc.require_pilot_recipe(version, pin, "wan3")
    if version.get("preview_asset_id"):
        raise denied
    return pin, "wan3"


@router.get("/api/trends/config")
def public_config(response: Response, user: dict | None = Depends(get_optional_workspace_user)):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"
    result = svc.public_config(user)
    return result


@router.get("/api/trends/models", dependencies=[Depends(require_workshop_admission)])
def model_registry(user: dict = Depends(get_current_workspace_user)):
    svc.require_draft_access(user)
    return {"items": svc.registry(creator=True)}


@router.get("/api/trends", dependencies=[Depends(require_workshop_admission)])
def catalog(
    type: str = "", sort: str = "trending", q: str = "", category: str = "",
    offset: int = 0, cursor: int | None = None, limit: int = 24,
    collection: str = "", launchable: bool = False,
):
    sorts = {"all": "trending", "newest": "new", "most_liked": "loved", "favorites": "loved", "nabex": "featured"}
    return svc.public_read("catalog", lambda: svc.list_public(
        media_type=type, sort=sorts.get(sort, sort), q=q, category="",
        offset=cursor if cursor is not None else offset, limit=limit,
        photo_collection=collection, launchable_photos=launchable,
        photo_launch_enabled=workshop_generation_enabled() and os.getenv(_PHOTO_BUYER_RELEASE_ENV) == "1",
    ))


def _pilot_cover_version(user: dict, trend_id: str, version_id: str | None, result_type: str) -> str:
    denied = HTTPException(403, "Cover upload unavailable")
    if result_type != "image" or _pilot_scope(user, single_author=True) is None:
        raise denied
    owner = svc.uid(user)
    card = svc.entity_id(trend_id)
    if hashlib.sha256(card.encode()).hexdigest() == "31baeac3ad88cec0b6657ffeb4dd9357181611e80949911e502bbd87080bba5b":
        # The single-account pilot and creator check both apply to this cover.
        trend = svc.get_trend(card, owner_id=owner)
        draft = trend.get("draft_version_id")
        if (not draft or (version_id and version_id != draft)
                or trend.get("current_version_id") or trend.get("type") != "video"
                or trend.get("status") not in {"draft", "test_required"}):
            raise denied
        return draft
    pin = svc.private_test_version(svc.config(required=True), owner, card)
    # Restrict this exception to one approved author/card/version without publishing IDs.
    scope = hashlib.sha256(f"{owner}:{card}:{pin}".encode()).hexdigest()
    if scope != "35b67fb0cc64e47e92c7e9055786f92b8dcc94dfd3ae7c4ace4ba917e2c1868d" or (version_id and version_id != pin):
        raise denied
    trend = svc.get_trend(card, owner_id=owner)
    if (trend.get("draft_version_id") != pin or trend.get("current_version_id")
            or trend.get("type") != "video" or trend.get("status") in {"published", "moderation", "hidden", "suspended"}):
        raise denied
    version = svc.version_for(trend, creator=True)
    if (version.get("id") != pin or version.get("status") != "ready_for_review"
            or not version.get("preview_asset_id")):
        raise denied
    return pin



@router.post("/api/trends/{card}/versions/{version}/meeting-preview",
             dependencies=[Depends(require_workshop_admission), Depends(mutation_guard)])
def import_meeting_preview(card: str, version: str, file: UploadFile = File(...),
                           user: dict = Depends(get_current_workspace_user)):
    owner = svc.uid(user)
    scope = hashlib.sha256(f"{owner}:{card}:{version}".encode()).hexdigest()
    if scope != "b6fccd93aab849e0dd810556899a8240003e75dec879b3426aeda85b7f7ba18d" or _pilot_scope(user, single_author=True) is None:
        raise HTTPException(403, "Preview import unavailable")
    trend = svc.get_trend(card, owner_id=owner)
    draft = svc.version_for(trend, creator=True)
    if (trend.get("current_version_id") or trend.get("draft_version_id") != version
            or trend.get("status") != "test_required" or trend.get("type") != "video"
            or draft.get("id") != version or draft.get("status") != "test_required"):
        raise HTTPException(409, "Draft has changed")
    digest = "a6ca921654693901f9243e2f8ff3381ed70f3506e38ccf56c5652f1c8b3e9188"
    raw = file.file.read(5837567 + 1)
    if len(raw) != 5837567 or hashlib.sha256(raw).hexdigest() != digest:
        raise HTTPException(422, "Unexpected preview file")
    asset_id = "7dee39ed-4712-4bb8-bb32-c39b3b088940"
    if draft.get("preview_asset_id") not in (None, asset_id):
        raise HTTPException(409, "Preview already assigned")
    if not draft.get("preview_asset_id"):
        assets.store_imported_preview(raw, owner, card, version, asset_id)
        svc.db().table("trend_versions").update({"preview_asset_id": asset_id}).eq(
            "id", version).eq("trend_id", card).eq("status", "test_required").is_(
            "preview_asset_id", "null").execute()
    current = svc.version_for(svc.get_trend(card, owner_id=owner), creator=True)
    if current.get("id") != version or current.get("preview_asset_id") != asset_id:
        raise HTTPException(409, "Draft changed during import")
    return {"preview_asset_id": asset_id}


@router.post("/api/trends/assets", dependencies=[Depends(require_workshop_admission), Depends(mutation_guard)])
async def upload_asset(file: UploadFile = File(...), trend_id: str = Form(...), kind: str = Form(...), result_type: str = Form("image"), trend_version_id: str | None = Form(None), user: dict = Depends(get_current_workspace_user)):
    try:
        if kind not in assets.UPLOAD_KINDS:
            raise svc.TrendError("Загрузка демонстрационного результата запрещена.")
        if result_type not in {"image", "video", "audio"}:
            raise svc.TrendError("Неподдерживаемый тип файла.")
        if kind == "input":
            card_id = svc.entity_id(trend_id)
            if _WAN3_PILOT_ENV in os.environ or card_id in svc.PHOTO_BUYER_RELEASE:
                require_workshop_generation()
                pinned_version, model = workshop_pilot(card_id, user)
                if trend_version_id and svc.entity_id(trend_version_id) != pinned_version:
                    raise svc.TrendError("Эта версия тренда недоступна в пилоте Мастерской.", 403)
                if card_id in svc.PHOTO_BUYER_RELEASE:
                    trend = await asyncio.to_thread(svc.get_trend, card_id)
                    version = await asyncio.to_thread(svc.version_for, trend)
                    svc.require_pilot_recipe(version, pinned_version, model)
                    if version.get("launch_review_required"):
                        raise svc.TrendError("Запуск ожидает решения модератора.", 403)
                trend_version_id = pinned_version
        await asyncio.to_thread(svc.config, required=True)
        if kind == "test_input":
            pin = await asyncio.to_thread(author_test_pin, trend_id, user)
            if pin and (result_type != "image" or trend_version_id != pin[0]):
                raise HTTPException(403, "Недоступный материал теста.")
        elif kind in {"cover", "fixed"}:
            await asyncio.to_thread(svc.require_draft_access, user)
            author = await asyncio.to_thread(svc.ensure_creator, user)
            draft = await asyncio.to_thread(svc.get_trend, trend_id, owner_id=author)
            if draft.get("review_pending") or draft.get("status") == "suspended":
                raise svc.TrendError("Черновик недоступен для загрузки.", 409)
            if trend_version_id and trend_version_id != draft.get("draft_version_id"):
                raise svc.TrendError("Версия черновика изменилась.", 409)
        owner = await asyncio.to_thread(svc.uid, user)
        maximum = await asyncio.to_thread(assets.preflight_upload, owner_id=owner, trend_id=trend_id, version_id=trend_version_id, kind=kind, result_type=result_type)
        await asyncio.to_thread(svc.rpc, "rate", user_id=owner, trend_id=svc.entity_id(trend_id), action="upload")
        if file.size is not None and file.size > maximum:
            raise svc.TrendError("Файл слишком большой.", 413)
        # Multipart data may already be spooled by ASGI. This bounds application
        # memory; deployment must ALSO set its reverse-proxy request body limit.
        raw = await file.read(maximum + 1)
    finally:
        await file.close()
    if len(raw) > maximum:
        raise svc.TrendError("Файл слишком большой.", 413)
    row = await asyncio.to_thread(assets.upload_asset, raw, owner_id=owner, trend_id=trend_id, version_id=trend_version_id, kind=kind, result_type=result_type)
    return {key: row.get(key) for key in ("id", "kind", "result_type", "content_type", "size_bytes", "metadata")}


_thumbnail_read = BoundedSemaphore(2)
_thumbnail_shared = Lock()


@router.get("/api/trends/media/{asset_id}", dependencies=[Depends(require_workshop_admission)])
def published_media(asset_id: str, request: Request, display: str = ""):
    # Recheck publication and ownership before every attempt, even on cache hits.
    def read():
        if display != "thumb":
            return _read_published_media(asset_id, request, display)
        # Bound contention per API process. Release before retry backoff.
        started = perf_counter()
        acquired = _thumbnail_read.acquire(timeout=5)
        request.state.thumbnail_wait_ms = getattr(request.state, "thumbnail_wait_ms", 0.0) + (
            perf_counter() - started
        ) * 1000
        request.state.thumbnail_attempts = getattr(request.state, "thumbnail_attempts", 0) + 1
        if not acquired:
            raise HTTPException(503, "Thumbnail busy", headers={"Retry-After": "1"})
        try:
            if _thumbnail_shared.acquire(blocking=False):
                try:
                    return _read_published_media(asset_id, request, display)
                finally:
                    _thumbnail_shared.release()
            # Only one thumbnail at a time uses the shared Supabase transport.
            with svc.isolated_public_read_connection():
                return _read_published_media(asset_id, request, display)
        finally:
            _thumbnail_read.release()

    return svc.public_read("thumbnail" if display == "thumb" else "media", read)


def _read_published_media(asset_id: str, request: Request, display: str) -> Response:
    svc.config(required=True)
    row = svc.one("trend_assets", id=svc.entity_id(asset_id))
    if not row or row.get("deleted_at") or row.get("bucket") != assets.PUBLIC_BUCKET:
        raise svc.TrendError("Файл не найден.", 404)
    trend = svc.one("trends", id=row["trend_id"])
    if not trend or trend.get("status") != "published" or trend.get("deleted_at") or row.get("owner_id") != trend.get("creator_id"):
        raise svc.TrendError("Файл не найден.", 404)
    if row.get("kind") == "cover":
        allowed = trend.get("type") == "video" and row.get("result_type") == "image" and trend.get("video_cover_asset_id") == row["id"]
    elif row.get("kind") == "preview":
        version = svc.one("trend_versions", id=trend.get("current_version_id"), trend_id=trend["id"]) if trend.get("current_version_id") else None
        allowed = bool(version and version.get("preview_asset_id") == row["id"] and row.get("trend_version_id") == version["id"])
    else:
        allowed = False
    if not allowed:
        raise svc.TrendError("Файл не найден.", 404)
    if display and row.get("result_type") == "image":
        from app.services.trend_media import response
        return response(row, display, request)
    # Signed access to approved media expires in 60s; draft/private references
    # never reach this branch. Do not cache this authorization redirect.
    return RedirectResponse(assets.signed_preview_url(row), status_code=307, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


@router.get("/api/trends/assets/{asset_id}")
def creator_asset(asset_id: str, request: Request, display: str = "", user: dict = Depends(get_current_workspace_user)):
    owner = svc.uid(user)
    if asset_id == "7dee39ed-4712-4bb8-bb32-c39b3b088940":
        # Recheck ownership on every read attempt. Storage handles byte ranges.
        def preview_location():
            asset = assets.get_owned_asset(asset_id, owner)
            return assets.signed_preview_url(asset)

        location = svc.public_read("media", preview_location)
        return RedirectResponse(location, status_code=307, headers={
            "Cache-Control": "private, no-store", "Vary": "Cookie, Authorization",
            "Referrer-Policy": "no-referrer",
        })
    if display:
        def read_display():
            row = assets.get_owned_asset(asset_id, owner)
            if row.get("result_type") != "image":
                return row
            return trend_media.response(row, display, request)

        display_result = svc.public_read("media", read_display)
        if isinstance(display_result, Response):
            return display_result
        row = display_result
    else:
        row = assets.get_owned_asset(asset_id, owner)
    bucket, key = assets._check_asset_location(row)
    raw = bytes(assets._client().storage.from_(bucket).download(key))
    return Response(raw, media_type=row["content_type"], headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})


@router.get("/api/trends/runs/{run_id}")
def run_status(run_id: str, user: dict = Depends(get_current_workspace_user)):
    row = svc.one("trend_runs", id=svc.entity_id(run_id), buyer_user_id=svc.uid(user))
    if not row:
        raise svc.TrendError("Генерация не найдена.", 404)
    return svc.safe_run(row)


@router.get("/api/trends/operations/{idempotency_key}")
def operation_status(idempotency_key: str, user: dict = Depends(get_current_workspace_user)):
    row = svc.one("trend_runs", idempotency_key=svc.entity_id(idempotency_key), buyer_user_id=svc.uid(user))
    if not row:
        raise svc.TrendError("Запуск пока не найден.", 404)
    return svc.safe_run(row)


@router.get("/api/trends/creators/{creator_id}", dependencies=[Depends(require_workshop_admission)])
def public_creator(creator_id: int):
    svc.config(required=True)
    profile = svc.creator_profile(creator_id)
    rows = svc.db().table("trends").select("*").eq("creator_id", creator_id).eq("status", "published").is_("deleted_at", "null").order("published_at", desc=True).limit(100).execute().data or []
    cache = svc.projection_cache(rows)
    return {**profile, "published_trends": len(rows), "likes_count": sum(int(r["likes_count"]) for r in rows), "successful_runs": sum(int(r["successful_runs"]) for r in rows), "items": [svc.public_trend(row, cache=cache) for row in rows]}


@router.get("/api/trends/{slug}", dependencies=[Depends(require_workshop_admission)])
def public_detail(slug: str, response: Response, user: dict | None = Depends(get_optional_workspace_user)):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"
    viewer_id = svc.uid(user) if user else None

    def read():
        cache = {"settings": svc.config(required=True)}
        trend = svc.get_trend(slug)
        result = svc.public_trend(trend, viewer_id=viewer_id, detailed=True, cache=cache)
        version = cache.get("versions", {}).get(result.get("current_version_id")) or {}
        return result, version

    result, version = svc.public_read("detail", read)
    photo_buyer_release = result["id"] in svc.PHOTO_BUYER_RELEASE
    paused = (
        not workshop_generation_enabled()
        or bool(version.get("launch_review_required"))
        or (photo_buyer_release and os.getenv(_PHOTO_BUYER_RELEASE_ENV) != "1")
    )
    if not paused and (_WAN3_PILOT_ENV in os.environ or photo_buyer_release):
        allowed = False
        if user and result.get("available"):
            try:
                pilot = workshop_pilot(result["id"], user)
                if pilot is not None:
                    if photo_buyer_release:
                        svc.require_photo_buyer_terms(result["id"], version, result["slots"], result["price_tokens"])
                    else:
                        svc.require_pilot_recipe(version, *pilot)
                    allowed = True
            except (HTTPException, svc.TrendError):
                # Admission is private. Denial must not hide the public preview.
                pass
        result = {**result, "generation_allowed": allowed}
    return {**result, "generation_paused": paused}


@router.post("/api/trends/{trend_id}/quote", dependencies=[Depends(require_workshop_admission), Depends(mutation_guard)])
def quote(trend_id: str, payload: dict, user: dict = Depends(get_current_workspace_user)):
    payload_object(payload)
    trend_id = svc.entity_id(trend_id)
    is_test = payload.get("test") is True
    if is_test and _WAN3_PILOT_ENV in os.environ:
        pilot = author_test_pin(trend_id, user)
        return svc.create_quote(trend_id, svc.uid(user), is_test=True, pilot=pilot)
    if not is_test and (_WAN3_PILOT_ENV in os.environ or trend_id in svc.PHOTO_BUYER_RELEASE):
        require_workshop_generation()
        pilot = workshop_pilot(trend_id, user)
        return svc.create_quote(trend_id, svc.uid(user), pilot=pilot)
    return svc.create_quote(trend_id, svc.uid(user), is_test=is_test)


@router.post("/api/trends/{trend_id}/run", dependencies=[Depends(require_workshop_admission), Depends(require_workshop_generation), Depends(mutation_guard)])
def run_trend(trend_id: str, payload: dict, user: dict = Depends(get_current_workspace_user)):
    trend_id = svc.entity_id(trend_id)
    pilot = workshop_pilot(trend_id, user)
    if pilot is not None:
        version, model = pilot
        return svc.start_generation(
            trend_id, svc.uid(user), payload_object(payload), pilot_version=version, pilot_model=model,
        )
    return svc.start_generation(trend_id, svc.uid(user), payload_object(payload))


@router.post("/api/trends/{trend_id}/like", dependencies=[Depends(mutation_guard)])
def like(trend_id: str, request: Request, user: dict = Depends(get_current_workspace_user)):
    svc.config(required=True)
    owner = svc.uid(user)
    _, ip_hash = svc.event_fingerprint(owner, "", request.client.host if request.client else "")
    return svc.rpc("like", trend_id=svc.entity_id(trend_id), user_id=owner, liked=True, ip_hash=ip_hash)


@router.delete("/api/trends/{trend_id}/like", dependencies=[Depends(mutation_guard)])
def unlike(trend_id: str, request: Request, user: dict = Depends(get_current_workspace_user)):
    svc.config(required=True)
    owner = svc.uid(user)
    _, ip_hash = svc.event_fingerprint(owner, "", request.client.host if request.client else "")
    return svc.rpc("like", trend_id=svc.entity_id(trend_id), user_id=owner, liked=False, ip_hash=ip_hash)


@router.post("/api/trends/{trend_id}/view", dependencies=[Depends(mutation_guard)])
def view(trend_id: str, payload: dict, request: Request, response: Response, user: dict | None = Depends(get_optional_workspace_user)):
    svc.public_read("view_config", lambda: svc.config(required=True))
    ua = request.headers.get("user-agent", "").lower()
    if any(word in ua for word in ("bot", "crawler", "spider", "preview", "headless")):
        return {"recorded": False}
    session = request.cookies.get("nabex_trend_session", "")
    if not re.fullmatch(r"[a-f0-9]{32}", session):
        session = uuid4().hex
        response.set_cookie("nabex_trend_session", session, max_age=86400 * 30, secure=True, httponly=True, samesite="lax")
    owner = svc.uid(user) if user else None
    session_hash, ip_hash = svc.event_fingerprint(owner, session, request.client.host if request.client else "")
    source, meta = svc.traffic_source(payload_object(payload), str(payload.get("referrer") or "")[:1000])
    return svc.record_view(
        trend_id=svc.entity_id(trend_id), user_id=owner, session_hash=session_hash,
        ip_hash=ip_hash, source=source, metadata=meta,
    )


@router.post("/api/trends/{trend_id}/reports", dependencies=[Depends(mutation_guard)])
def report(trend_id: str, payload: dict, user: dict = Depends(get_current_workspace_user)):
    svc.config(required=True)
    payload_object(payload)
    return svc.rpc("report", trend_id=svc.entity_id(trend_id), user_id=svc.uid(user), category=str(payload.get("category") or "other")[:80], description=str(payload.get("description") or payload.get("comment") or "")[:2000])


@router.get("/api/creator/trends")
def creator_trends(response: Response, user: dict = Depends(get_current_workspace_user),
                   include_token_rewards: bool = False):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"
    owner = svc.uid(user)

    def read():
        rows = svc.rpc("creator_cards", user_id=owner) or []
        if isinstance(rows, dict):
            rows = [rows]
        cache = svc.projection_cache(rows, creator=True)
        return {"items": [svc.creator_detail(row, cache=cache) for row in rows], "stats": svc.creator_stats(owner)}

    result = svc.public_read("creator", read)
    if include_token_rewards:
        try:
            result["token_rewards"] = svc.rpc("author_token_summary", user_id=owner)
        except svc.TrendError as error:
            if error.status != 503:
                raise
            result["token_rewards"] = None
    return result


@router.get("/api/creator/token-rewards")
def creator_token_rewards(response: Response, user: dict = Depends(get_current_workspace_user)):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"
    owner = svc.uid(user)
    return {"token_rewards": svc.public_read("creator", lambda: svc.rpc("author_token_summary", user_id=owner))}


@router.post("/api/creator/trends", dependencies=[Depends(mutation_guard)])
def create_trend(payload: dict, user: dict = Depends(get_current_workspace_user)):
    return svc.save_trend(user, payload_object(payload))


@router.get("/api/creator/trends/{trend_id}")
def creator_trend(trend_id: str, user: dict = Depends(get_current_workspace_user)):
    return svc.creator_detail(svc.get_trend(trend_id, owner_id=svc.uid(user)))


@router.patch("/api/creator/trends/{trend_id}", dependencies=[Depends(mutation_guard)])
def edit_trend(trend_id: str, payload: dict, user: dict = Depends(get_current_workspace_user)):
    return svc.save_trend(user, payload_object(payload), trend_id=trend_id)


@router.post("/api/creator/trends/{trend_id}/test-generate", dependencies=[Depends(require_workshop_admission), Depends(require_workshop_generation), Depends(mutation_guard)])
def test_trend(trend_id: str, payload: dict, user: dict = Depends(get_current_workspace_user)):
    pin = author_test_pin(trend_id, user)
    if pin:
        return svc.start_generation(trend_id, svc.uid(user), payload_object(payload), is_test=True,
                                    pilot_version=pin[0], pilot_model=pin[1])
    return svc.start_generation(trend_id, svc.uid(user), payload_object(payload), is_test=True)


@router.post("/api/creator/trends/{trend_id}/submit", dependencies=[Depends(mutation_guard)])
def submit_trend(trend_id: str, payload: dict | None = None, user: dict = Depends(get_current_workspace_user)):
    svc.require_creation()
    return svc.change_lifecycle(trend_id, svc.uid(user), "submit", expected_revision=(payload or {}).get("revision"))


@router.post("/api/creator/trends/{trend_id}/submit-preview", dependencies=[Depends(mutation_guard)])
async def submit_author_preview(trend_id: str, version_id: str = Form(...), revision: int = Form(...),
                                file: UploadFile = File(...), user: dict = Depends(get_current_workspace_user)):
    try:
        await asyncio.to_thread(svc.require_draft_access, user)
        owner = await asyncio.to_thread(svc.ensure_creator, user)
        trend_id, version_id = svc.entity_id(trend_id), svc.entity_id(version_id)
        trend = await asyncio.to_thread(svc.get_trend, trend_id, owner_id=owner)
        if trend.get("draft_version_id") != version_id or trend.get("status") == "suspended":
            raise svc.TrendError("Версия черновика недоступна.", 409)
        await asyncio.to_thread(svc.rpc, "rate", user_id=owner, trend_id=trend_id, action="upload")
        result_type = "image" if trend["type"] == "photo" else "video"
        maximum = assets.MAX_IMAGE_BYTES if result_type == "image" else assets.MAX_MEDIA_BYTES
        if file.size is not None and file.size > maximum:
            raise svc.TrendError("Файл слишком большой.", 413)
        raw = await file.read(maximum + 1)
        if len(raw) > maximum:
            raise svc.TrendError("Файл слишком большой.", 413)
    finally:
        await file.close()
    asset = await asyncio.to_thread(assets.store_author_preview, raw, owner_id=owner, trend_id=trend_id,
                                    version_id=version_id, result_type=result_type)
    return await asyncio.to_thread(svc.rpc, "submit_preview", user_id=owner, trend_id=trend_id,
                                  version_id=version_id, asset_id=asset["id"], expected_revision=revision)


@router.post("/api/creator/trends/{trend_id}/hide", dependencies=[Depends(mutation_guard)])
def hide_trend(trend_id: str, payload: dict | None = None, user: dict = Depends(get_current_workspace_user)):
    return svc.change_lifecycle(trend_id, svc.uid(user), "hide", expected_revision=(payload or {}).get("revision"))


@router.post("/api/creator/trends/{trend_id}/restore", dependencies=[Depends(mutation_guard)])
def restore_trend(trend_id: str, payload: dict | None = None, user: dict = Depends(get_current_workspace_user)):
    return svc.change_lifecycle(trend_id, svc.uid(user), "restore", expected_revision=(payload or {}).get("revision"))


@router.delete("/api/creator/trends/{trend_id}", dependencies=[Depends(mutation_guard)])
def delete_trend(trend_id: str, user: dict = Depends(get_current_workspace_user)):
    return svc.change_lifecycle(trend_id, svc.uid(user), "delete")


@router.get("/api/creator/trends/{trend_id}/stats")
def trend_stats(trend_id: str, user: dict = Depends(get_current_workspace_user)):
    return svc.creator_stats(svc.uid(user), trend_id)


@router.get("/api/creator/wallet")
def wallet(user: dict = Depends(get_current_workspace_user)):
    return finance.wallet(svc.uid(user)) | {"min_payout_kopecks": svc.config().get("min_payout_kopecks", 100000)}


@router.get("/api/creator/ledger")
def ledger(user: dict = Depends(get_current_workspace_user)):
    return {"items": finance.ledger(svc.uid(user))}


@router.get("/api/creator/payouts")
def payouts(user: dict = Depends(get_current_workspace_user)):
    return {"items": finance.payouts(svc.uid(user))}


@router.post("/api/creator/payouts", dependencies=[Depends(mutation_guard)])
def request_payout(payload: dict, user: dict = Depends(get_current_workspace_user)):
    payload_object(payload)
    if not svc.config().get("payouts_enabled"):
        raise svc.TrendError("Вывод средств пока не включён.", 403)
    amount = payload.get("amount_kopecks")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
        raise svc.TrendError("Укажите сумму выплаты.")
    details = payload.get("details") or {"payout_details": str(payload.get("payout_details") or "")[:4000]}
    if not isinstance(details, dict) or len(json.dumps(details)) > 8000:
        raise svc.TrendError("Проверьте реквизиты выплаты.")
    return finance.request_payout(svc.uid(user), amount, idempotency_key=svc.entity_id(payload.get("idempotency_key")), details=details)


@router.post("/api/creator/payouts/{payout_id}/cancel", dependencies=[Depends(mutation_guard)])
def cancel_payout(payout_id: str, user: dict = Depends(get_current_workspace_user)):
    return finance.cancel_own_payout(svc.uid(user), svc.entity_id(payout_id))


@router.get("/api/admin/trends/config", dependencies=[Depends(admin)])
def admin_config():
    return svc.config()


@router.patch("/api/admin/trends/config", dependencies=[Depends(admin)])
def admin_save_config(payload: dict):
    return svc.rpc("admin_config", patch=svc.validate_config(payload_object(payload)), admin_id=ADMIN_ACTOR_ID)


@router.get("/api/admin/trends/models", dependencies=[Depends(admin)])
def admin_models():
    return {"items": svc.registry()}


@router.patch("/api/admin/trends/models", dependencies=[Depends(admin)])
def admin_save_models(payload: dict):
    payload_object(payload)
    from app.services.trend_registry import get_model
    models = payload.get("models", [payload])
    if not isinstance(models, list) or len(models) > 20:
        raise svc.TrendError("Некорректные настройки моделей.")
    changes = []
    for item in models:
        spec = get_model(item.get("model_key"))
        patch = {k: item[k] for k in ("enabled", "creation_enabled") if k in item}
        if "run_enabled" in item:
            patch["enabled"] = item["run_enabled"]
        if any(not isinstance(v, bool) for v in patch.values()):
            raise svc.TrendError("Некорректный переключатель модели.")
        changes.append({"model_key": spec["key"], **patch})
    return svc.rpc("admin_models", models=changes)


@router.get("/api/admin/trends/reports", dependencies=[Depends(admin)])
def admin_reports():
    return {"items": svc.db().table("trend_reports").select("*").order("created_at", desc=True).limit(200).execute().data or []}


@router.post("/api/admin/trends/reports/{report_id}", dependencies=[Depends(admin)])
@router.patch("/api/admin/trends/reports/{report_id}", dependencies=[Depends(admin)])
def admin_resolve_report(report_id: str, payload: dict):
    if payload.get("status") not in {"resolved", "dismissed"}:
        raise svc.TrendError("Некорректный статус жалобы.")
    return svc.db().table("trend_reports").update({"status": payload["status"], "admin_note": str(payload.get("note") or "")[:2000]}).eq("id", svc.entity_id(report_id)).execute().data


@router.get("/api/admin/trends/creators", dependencies=[Depends(admin)])
def admin_creators():
    rows = svc.db().table("trend_creators").select("*").order("created_at", desc=True).limit(200).execute().data or []
    return {"items": [r | {"wallet": finance.wallet(r["user_id"])} for r in rows]}


@router.get("/api/admin/trends/creators/{creator_id}", dependencies=[Depends(admin)])
def admin_creator(creator_id: int):
    creator = svc.one("trend_creators", user_id=creator_id)
    if not creator:
        raise svc.TrendError("Автор не найден.", 404)
    runs = svc.db().table("trend_runs").select("id,buyer_user_id,status,total_tokens,created_at,is_test").eq("creator_id", creator_id).order("created_at", desc=True).limit(200).execute().data or []
    inbound = {}
    for run in runs:
        if run["status"] == "completed" and not run["is_test"]:
            buyer = int(run["buyer_user_id"])
            inbound[buyer] = inbound.get(buyer, 0) + 1
    outbound = svc.db().table("trend_runs").select("creator_id,total_tokens,created_at").eq("buyer_user_id", creator_id).eq("status", "completed").eq("is_test", False).order("created_at", desc=True).limit(200).execute().data or []
    circular = sorted({int(r["creator_id"]) for r in outbound if int(r["creator_id"]) in inbound and int(r["creator_id"]) != creator_id})
    return {"creator": creator, "wallet": finance.wallet(creator_id), "ledger": finance.ledger(creator_id),
            "signals": {"recent_runs": runs, "self_uses": sum(1 for r in runs if r["buyer_user_id"] == creator_id and not r["is_test"]),
                        "unique_buyers": len({r["buyer_user_id"] for r in runs}), "circular_generation_accounts": circular,
                        "repeated_buyers": [{"user_id": key, "successful_runs": value} for key, value in sorted(inbound.items(), key=lambda item: -item[1]) if value >= 5],
                        "scope": "Последние 200 запусков. Сигналы требуют ручной проверки и сами по себе не доказывают нарушение."}}



@router.post("/api/admin/trends/creators/{creator_id}/freeze", dependencies=[Depends(admin)])
def freeze(creator_id: int, payload: dict):
    if not all(isinstance(payload.get(k), bool) for k in ("balance_frozen", "payouts_frozen")) or not str(payload.get("reason") or "").strip():
        raise svc.TrendError("Укажите причину и параметры блокировки.")
    return finance.set_freeze(creator_id, balance_frozen=payload["balance_frozen"], payouts_frozen=payload["payouts_frozen"], admin_id=ADMIN_ACTOR_ID, reason=str(payload["reason"])[:2000])


@router.post("/api/admin/trends/creators/{creator_id}/status", dependencies=[Depends(admin)])
def creator_status(creator_id: int, payload: dict):
    if payload.get("status") not in {"active", "suspended"} or not payload.get("reason"):
        raise svc.TrendError("Укажите статус и причину.")
    return svc.rpc("creator_status", user_id=creator_id, status=payload["status"], reason=str(payload["reason"])[:2000])


@router.get("/api/admin/trends/payouts", dependencies=[Depends(admin)])
def admin_payouts():
    return {"items": svc.db().table("creator_payouts").select("*").order("created_at", desc=True).limit(200).execute().data or []}


@router.post("/api/admin/trends/payouts/{payout_id}", dependencies=[Depends(admin)])
def admin_payout_action(payout_id: str, payload: dict):
    action = {"paid": "pay", "rejected": "reject", "approved": "approve"}.get(payload.get("action"), payload.get("action"))
    if action not in {"approve", "pay", "reject", "cancel"}:
        raise svc.TrendError("Неизвестное действие.")
    evidence = str(payload.get("payment_reference") or "")[:1000]
    note = str(payload.get("note") or "")[:2000]
    if action == "pay" and not (evidence or note).strip():
        raise svc.TrendError("Укажите подтверждение фактической выплаты.")
    return finance.update_payout(payout_id, action, admin_id=ADMIN_ACTOR_ID, note=(note + " " + evidence).strip())


@router.get("/api/admin/trends/finance", dependencies=[Depends(admin)])
def admin_finance():
    return {"wallets": svc.db().table("creator_wallets").select("*").order("updated_at", desc=True).limit(200).execute().data or [],
            "items": svc.db().table("creator_ledger").select("*").order("created_at", desc=True).limit(200).execute().data or [],
            "runs": svc.db().table("trend_runs").select("id,trend_id,buyer_user_id,creator_id,status,total_tokens,creator_reward_kopecks,created_at,error").eq("status", "needs_reconciliation").limit(200).execute().data or [],
            "archives": svc.db().table("workspace_video_archive_jobs").select("generation_id,user_id,status,attempts,next_attempt_at,last_error_code,updated_at").in_("status", ["pending", "running", "needs_review"]).order("updated_at").limit(100).execute().data or []}


@router.post("/api/admin/trends/video-archives/{generation_id}/retry", dependencies=[Depends(admin)])
def admin_retry_video_archive(generation_id: str):
    from app.services.workspace_video_archive import rpc
    return rpc("retry", generation_id=svc.entity_id(generation_id))


@router.post("/api/admin/trends/runs/{run_id}/refund", dependencies=[Depends(admin)])
def admin_refund(run_id: str, payload: dict):
    if not str(payload.get("reason") or "").strip():
        raise svc.TrendError("Укажите основание возврата после проверки операции.")
    return finance.refund_run(run_id, reason=str(payload["reason"])[:2000], allow_completed=True)


@router.get("/api/admin/trends/assets/{asset_id}", dependencies=[Depends(admin)])
def admin_asset(asset_id: str, request: Request, display: str = ""):
    row = svc.one("trend_assets", id=svc.entity_id(asset_id))
    if not row:
        raise svc.TrendError("Файл не найден.", 404)
    if display and row.get("result_type") == "image":
        from app.services.trend_media import response
        return response(row, display, request)
    bucket, key = assets._check_asset_location(row)
    raw = bytes(assets._client().storage.from_(bucket).download(key))
    return Response(raw, media_type=row["content_type"], headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})


@router.get("/api/admin/trends", dependencies=[Depends(admin)])
def admin_list(status: str = ""):
    query = svc.db().table("trends").select("*").is_("deleted_at", "null")
    if status == "moderation":
        query = query.eq("review_pending", True)
    elif status:
        query = query.eq("status", status)
    rows = query.order("updated_at", desc=True).limit(100).execute().data or []
    cache = svc.projection_cache(rows, creator=True)
    return {"items": [svc.creator_detail(row, cache=cache) for row in rows]}


@router.get("/api/admin/trends/categories", dependencies=[Depends(admin)])
def categories():
    return {"items": svc.db().table("trend_categories").select("*").order("position").execute().data or []}


@router.patch("/api/admin/trends/categories", dependencies=[Depends(admin)])
def edit_category(payload: dict):
    if not re.fullmatch(r"[a-z0-9_-]{1,80}", str(payload.get("key") or "")) or not str(payload.get("title") or "").strip():
        raise svc.TrendError("Укажите ключ и название категории.")
    return svc.db().table("trend_categories").upsert({"key": payload["key"], "title": str(payload["title"])[:120], "position": int(payload.get("position") or 0), "enabled": payload.get("enabled", True) is True}).execute().data


@router.get("/api/admin/trends/{trend_id}", dependencies=[Depends(admin)])
def admin_detail(trend_id: str):
    trend = svc.get_trend(trend_id, admin=True)
    result = svc.creator_detail(trend)
    if trend.get("review_pending"):
        result["version"] = svc.one("trend_versions", id=trend["review_version_id"])
        result["slots"] = svc.slots_for(trend["review_version_id"])
        result["fixed_assets"] = svc.db().table("trend_fixed_assets").select("*").eq("trend_version_id", trend["review_version_id"]).order("position").execute().data or []
    return result | {"trend": (trend | (trend.get("review_metadata") or {})) if trend.get("review_pending") else trend, "recipe": (result.get("version") or {}).get("recipe_json", {}), "revision": trend["revision"]}


@router.post("/api/admin/trends/{trend_id}/moderate", dependencies=[Depends(admin)])
def moderate(trend_id: str, payload: dict):
    if payload.get("action") == "allow_launch":
        return svc.rpc("allow_author_launch", trend_id=svc.entity_id(trend_id),
                       version_id=svc.entity_id(payload.get("version_id")),
                       expected_revision=payload.get("revision"), admin_id=ADMIN_ACTOR_ID)
    return svc.rpc("moderate", trend_id=svc.entity_id(trend_id), action=str(payload.get("action") or ""), reason=str(payload.get("reason") or "")[:2000], expected_revision=payload.get("revision"), admin_id=ADMIN_ACTOR_ID)


@router.post("/api/admin/trends/{trend_id}/featured", dependencies=[Depends(admin)])
def featured(trend_id: str, payload: dict):
    if not isinstance(payload.get("featured"), bool):
        raise svc.TrendError("Некорректное значение.")
    return svc.db().table("trends").update({"featured": payload["featured"]}).eq("id", svc.entity_id(trend_id)).execute().data




def shell(*, trend: dict | None = None, admin_page: bool = False, unavailable: str | None = None) -> HTMLResponse:
    path = ROOT / ("trends-admin.html" if admin_page else "trends.html")
    source = path.read_text(encoding="utf-8")
    if trend:
        public = svc.public_trend(trend, detailed=True)
        canonical = (os.getenv("TREND_PUBLIC_ORIGIN") or "https://nabex.ru").rstrip("/") + public["url"]
        title = html.escape(public["title"] + " — Nabex")
        description = html.escape(public["description"][:300], quote=True)
        source = re.sub(r"<title>.*?</title>", lambda _: "<title>" + title + "</title>", source, count=1)
        source = re.sub(r'<meta name="description"[^>]*>', lambda _: '<meta name="description" content="' + description + '">', source, count=1)
        source = re.sub(r'<link rel="canonical"[^>]*>', lambda _: '<link rel="canonical" href="' + html.escape(canonical, quote=True) + '">', source, count=1)
        og = '<meta property="og:type" content="website"><meta property="og:title" content="' + title + '"><meta property="og:description" content="' + description + '"><meta property="og:url" content="' + html.escape(canonical, quote=True) + '">'
        if public.get("image_url"):
            og += '<meta property="og:image" content="' + html.escape(public["image_url"], quote=True) + '"><meta name="twitter:card" content="summary_large_image">'
        source = source.replace('</head>', og + '</head>')
        source = source.replace('</main>', '<noscript><h1>' + html.escape(public["title"]) + '</h1><p>' + html.escape(public["description"]) + '</p><p>Включите JavaScript, чтобы загрузить материалы и создать результат.</p></noscript></main>', 1)
    if unavailable:
        source = re.sub(r'<main\b[^>]*>.*?</main>', '<main class="tw-main"><div class="tw-empty">' + html.escape(unavailable) + '</div></main>', source, count=1, flags=re.S)
        source = re.sub(r'<script\b[^>]*>.*?</script>', '', source, flags=re.S)
        source = source.replace('</head>', '<meta name="robots" content="noindex,nofollow"></head>')
    return HTMLResponse(source, status_code=410 if unavailable == "Тренд удалён." else 404 if unavailable else 200,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin-when-cross-origin"})


@page_router.get("/trends", dependencies=[Depends(require_workshop_admission)])
@page_router.get("/trends.html", dependencies=[Depends(require_workshop_admission)])
def trend_catalog_page():
    if not svc.public_config().get("marketplace_enabled"):
        return shell(unavailable="Мастерская трендов пока недоступна.")
    return shell()


@page_router.get("/trend/{slug}", dependencies=[Depends(require_workshop_admission)])
def trend_page(slug: str):
    try:
        svc.config(required=True)
        trend = svc.get_trend(slug)
    except svc.TrendError as exc:
        return shell(unavailable="Тренд удалён." if exc.status == 410 else "Этот тренд временно недоступен.")
    return shell(trend=trend)


@page_router.get("/trends-admin.html")
def trend_admin_page():
    return shell(admin_page=True)


@page_router.get("/trends-sitemap.xml")
def sitemap():
    if workshop_is_closed() or not svc.public_config().get("marketplace_enabled"):
        return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>', media_type="application/xml")
    rows = []
    last_id = None
    while len(rows) < 50000:
        query = svc.db().table("trends").select("id,slug,updated_at").eq("status", "published").is_("deleted_at", "null").order("id").limit(500)
        if last_id:
            query = query.gt("id", last_id)
        batch = query.execute().data or []
        rows.extend(batch)
        if len(batch) < 500:
            break
        last_id = batch[-1]["id"]

    origin = (os.getenv("TREND_PUBLIC_ORIGIN") or "https://nabex.ru").rstrip("/")
    body = ''.join('<url><loc>' + html.escape(origin + '/trend/' + r['slug']) + '</loc><lastmod>' + html.escape(r['updated_at']) + '</lastmod></url>' for r in rows)
    return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + body + '</urlset>', media_type="application/xml")


@page_router.get("/trends.css")
@page_router.get("/trends.js")
@page_router.get("/trends-admin.js")
@page_router.get("/trends-nav.js")
@page_router.get("/trends-media.js")
def trend_static(request: Request):
    return FileResponse(ROOT / request.url.path.rsplit('/', 1)[-1], headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})
