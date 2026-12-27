"""Use the ordinary Seedance queues with staging-only infrastructure."""

import asyncio
import json
import os
from time import monotonic
from hashlib import sha256
from hmac import compare_digest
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
    from kling45_render_staging import _run_worker

    if GEN_QUEUE_NAME == WORKSPACE_MEDIA_QUEUE_NAME:
        raise RuntimeError("Website and Telegram require distinct staging queues")
    await asyncio.gather(
        worker_loop(),
        _consume_queue(WORKSPACE_MEDIA_QUEUE_NAME, "seedance-standard-staging"),
        _run_worker(),
    )


def create_app():
    configure(STAGING_SERVICE)
    from fastapi import Request
    from fastapi.responses import HTMLResponse, JSONResponse
    from app.services.workspace_auth import workspace_user_from_request
    from kling45_render_staging import create_app as create_existing_staging_app
    from main import app, process_telegram_update
    from seedance_toapis_stage import FAILURE_PROMPT, TRIAL_PROMPTS
    from staging_trends_telegram import SECRET_HASH
    from starlette.middleware.base import BaseHTTPMiddleware

    app.include_router(create_existing_staging_app().router)
    selected_until = 0.0
    prompt_until = 0.0

    @app.get("/staging/seedance-consent", response_class=HTMLResponse)
    def seedance_consent():
        return HTMLResponse("""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Согласия Workspace · NABEX staging</title>
<style>body{font:1rem system-ui;margin:3rem auto;padding:0 1rem;max-width:42rem}label{display:block;margin:1rem 0}button{padding:.65rem}</style>
<main><h1>Согласия Workspace</h1><p>Тестовая среда NABEX</p>
<form><label>Сессия staging <input id="session" type="password" autocomplete="off" required></label>
<label><input id="terms" type="checkbox" required> Принимаю <a href="https://nabex.ru/terms.html" target="_blank" rel="noopener">условия</a> и ознакомился с <a href="https://nabex.ru/privacy.html" target="_blank" rel="noopener">политикой конфиденциальности</a>.</label>
<label><input id="personal" type="checkbox" required> Даю <a href="https://nabex.ru/consent-personal-data.html" target="_blank" rel="noopener">согласие на обработку персональных данных</a>.</label>
<button>Подтвердить согласия на staging</button></form><p role="status"></p></main>
<script>
document.querySelector('form').addEventListener('submit', async event => {
  event.preventDefault();
  const status = document.querySelector('[role=status]');
  const session = document.querySelector('#session');
  const button = event.currentTarget.querySelector('button');
  button.disabled = true;
  try {
    const response = await fetch('/api/workspace/legal/accept-current', {
      method:'POST', headers:{'Content-Type':'application/json', Authorization:'Bearer '+session.value},
      body:JSON.stringify({terms_accepted:document.querySelector('#terms').checked, personal_data_accepted:document.querySelector('#personal').checked})
    });
    const data = await response.json();
    if (!response.ok || !data.legal_status?.complete) throw Error('Согласия не сохранены. Код ответа '+response.status+'.');
    session.value = '';
    status.textContent = 'Согласия сохранены в тестовой базе NABEX.';
  } catch (error) { status.textContent = error.message; button.disabled = false; }
});
</script></html>""", headers={"Cache-Control": "private, no-store"})

    def allowed_telegram_update(update):
        nonlocal selected_until, prompt_until
        callback = update.get("callback_query") or {}
        if callback:
            user = callback.get("from") or {}
            chat = (callback.get("message") or {}).get("chat") or {}
            allowed = (
                str(user.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                and chat.get("type") == "private"
                and str(chat.get("id")) == str(user.get("id"))
                and callback.get("data") == "seedance_prompt:done"
                and monotonic() < prompt_until
            )
            if allowed:
                prompt_until = 0.0
                selected_until = 0.0
            return allowed
        message = update.get("message") or {}
        user = message.get("from") or {}
        chat = message.get("chat") or {}
        if str(user.get("id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"] or chat.get("type") != "private":
            return False
        text = str(message.get("text") or "").strip().casefold()
        if text == "/seedance_standard":
            message.pop("text", None)
            message["web_app_data"] = {"data": json.dumps({
                "type": "seedance_settings",
                "provider": "seedance_kie",
                "seedance_model": "seedance-kie-720p",
                "flow": "text",
                "duration": 4,
                "aspect_ratio": "16:9",
            })}
            selected_until = monotonic() + 300
            prompt_until = 0.0
            return True
        if text in (FAILURE_PROMPT, "nabex standard telegram robot"):
            if monotonic() < selected_until:
                prompt_until = selected_until
                return True
            return False
        try:
            selection = json.loads((message.get("web_app_data") or {}).get("data") or "{}")
        except (TypeError, ValueError):
            return False
        allowed = (
            isinstance(selection, dict)
            and selection.get("type") == "seedance_settings"
            and selection.get("provider") == "seedance_kie"
            and selection.get("seedance_model") == "seedance-kie-720p"
            and selection.get("flow") == "text"
            and str(selection.get("duration")) == "4"
        )
        if allowed:
            selected_until = monotonic() + 300
            prompt_until = 0.0
        return allowed

    async def restrict(request: Request, call_next):
        path = request.url.path
        if path == "/api/workspace/legal/accept-current" and request.method == "POST":
            user = workspace_user_from_request(request)
            if (
                request.headers.get("origin") != "https://nabex-backend-stage.onrender.com"
                or not user
                or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]
            ):
                return JSONResponse({"detail": "Staging account required"}, status_code=403)
            return await call_next(request)
        if path == "/staging/telegram/trends" and request.method == "POST":
            header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if compare_digest(sha256(header.encode()).hexdigest(), SECRET_HASH):
                update = await request.json()
                if allowed_telegram_update(update):
                    return JSONResponse(await process_telegram_update(update))
            return await call_next(request)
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
        if path in {"/health", "/api/workspace/auth/telegram"} or path.startswith(("/api/workspace/video/job/", "/staging/")):
            return await call_next(request)
        return JSONResponse({"detail": "Staging route unavailable"}, status_code=404)

    app.add_middleware(BaseHTTPMiddleware, dispatch=restrict)
    return app


if __name__ == "__main__":
    asyncio.run(run_worker())

