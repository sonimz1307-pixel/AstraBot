"""Use the ordinary Seedance queues with staging-only infrastructure."""

import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx

from seedance_toapis_stage import STAGING_REDIS_HOST, STAGING_SERVICES
from toapis_staging import STAGING_SERVICE


STAGING_SUPABASE_HOST = "hdvxbqublximmgbmmybl.supabase.co"


def configure(service_id):
    if (
        service_id not in STAGING_SERVICES
        or os.getenv("RENDER_SERVICE_ID") != service_id
        or os.getenv("NABEX_STAGE_TOAPIS_STANDARD") != "1"
    ):
        raise RuntimeError("The Seedance acceptance launcher requires an enabled staging service")

    redis_url = os.environ["REDIS_URL"]
    if urlsplit(redis_url).hostname != STAGING_REDIS_HOST:
        raise RuntimeError("The Seedance acceptance launcher requires the staging Redis")
    supabase = urlsplit(os.environ["SUPABASE_URL"])
    if supabase.scheme != "https" or supabase.hostname != STAGING_SUPABASE_HOST:
        raise RuntimeError("The Seedance acceptance launcher requires nabex-trends-staging")
    if not os.getenv("SUPABASE_SERVICE_KEY") or not os.getenv("TOAPIS_STANDARD_TRIAL_KEY"):
        raise RuntimeError("Staging Supabase and restricted ToAPIs credentials are required")

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=8)
        bot = response.json().get("result") or {}
    except (httpx.RequestError, ValueError):
        raise RuntimeError("Could not verify the identity of the staging bot") from None
    if bot.get("username", "").casefold() != "nabexstagebot":
        raise RuntimeError("The Seedance acceptance launcher requires @NabexStageBot")

    os.environ["NABEX_STAGE_TOAPIS_REDIS_URL"] = redis_url
    os.environ["GEN_QUEUE_NAME"] = "stage_toapis_standard_gen"
    os.environ["WORKSPACE_MEDIA_QUEUE_NAME"] = "stage_toapis_standard_workspace"


async def run_worker():
    configure("srv-d8md6pjtqb8s73bugts0")
    from worker_gen import GEN_QUEUE_NAME, worker_loop
    from worker_workspace_media import WORKSPACE_MEDIA_QUEUE_NAME, _consume_queue

    if GEN_QUEUE_NAME == WORKSPACE_MEDIA_QUEUE_NAME:
        raise RuntimeError("Website and Telegram require distinct staging queues")
    await asyncio.gather(
        worker_loop(),
        _consume_queue(WORKSPACE_MEDIA_QUEUE_NAME, "seedance-standard-staging"),
    )


def create_app():
    configure(STAGING_SERVICE)
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from app.services.workspace_auth import workspace_user_from_request
    from main import app
    from seedance_toapis_stage import FAILURE_PROMPT, TRIAL_PROMPTS
    from starlette.middleware.base import BaseHTTPMiddleware

    def allowed_telegram_update(update):
        message = update.get("message") or {}
        user = message.get("from") or {}
        chat = message.get("chat") or {}
        if str(user.get("id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"] or chat.get("type") != "private":
            return False
        text = str(message.get("text") or "").strip().casefold()
        if text in ("/start", FAILURE_PROMPT, "nabex standard telegram robot"):
            return True
        try:
            selection = json.loads((message.get("web_app_data") or {}).get("data") or "{}")
        except (TypeError, ValueError):
            return False
        return (
            isinstance(selection, dict)
            and selection.get("type") == "seedance_settings"
            and selection.get("provider") == "seedance_kie"
            and selection.get("seedance_model") == "seedance-kie-720p"
            and selection.get("flow") == "text"
            and str(selection.get("duration")) == "4"
        )

    async def restrict(request: Request, call_next):
        path = request.url.path
        if path == "/api/workspace/video/run" and request.method == "POST":
            user = workspace_user_from_request(request)
            if not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                return JSONResponse({"detail": "Staging account required"}, status_code=403)
            # Read from the cached request body so the normal handler still receives the form.
            await request.body()
            form = await request.form()
            prompt = str(form.get("prompt") or "").strip().casefold()
            if (
                form.get("provider") != "seedance_kie" or form.get("model") != "seedance-kie-720p"
                or form.get("mode") != "text_to_video" or str(form.get("duration")) != "4"
                or (TRIAL_PROMPTS.get(prompt) != "website" and prompt != FAILURE_PROMPT)
            ):
                return JSONResponse({"detail": "Seedance Standard staging fixture required"}, status_code=400)
            return await call_next(request)
        if path == f"/webhook/{os.environ['WEBHOOK_SECRET']}" and request.method == "POST":
            if allowed_telegram_update(await request.json()):
                return await call_next(request)
            return JSONResponse({"ok": True})
        if path in {"/health", "/api/workspace/auth/telegram"} or path.startswith("/api/workspace/video/job/"):
            return await call_next(request)
        return JSONResponse({"detail": "Staging route unavailable"}, status_code=404)

    app.add_middleware(BaseHTTPMiddleware, dispatch=restrict)
    return app


if __name__ == "__main__":
    asyncio.run(run_worker())
