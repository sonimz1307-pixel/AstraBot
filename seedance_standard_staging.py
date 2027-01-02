"""Use the ordinary Seedance queues with staging-only infrastructure."""

import asyncio
import json
import os
import sys
from time import monotonic, time
from hashlib import sha256
from hmac import compare_digest
from urllib.parse import parse_qsl, urlsplit

import httpx

from app.services.staging_video_parts import DOWNLOAD_ROUTE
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
    if not os.getenv("SUPABASE_SERVICE_KEY"):
        raise RuntimeError("Staging Supabase and restricted ToAPIs credentials are required")

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=8)
        bot = response.json().get("result") or {}
    except (httpx.RequestError, ValueError):
        raise RuntimeError("Could not verify the identity of the staging bot") from None
    if bot.get("username", "").casefold() != "nabexstagebot":
        raise RuntimeError("The Seedance acceptance launcher requires @NabexStageBot")

    from happywan_first_frame_stage import QUEUE as happywan_frame_queue

    os.environ.update(
        NABEX_STAGE_HAPPYWAN_FIRST_FRAME="1",
        HAPPYWAN_GENERATION_ENABLED="1",
        HAPPYWAN_STAGING_MODE="1",
        HAPPYWAN_PRODUCTION_MODE="0",
        HAPPYWAN_STAGING_CONFIRMATION="I_CONFIRM_HAPPYWAN_STAGING_ONLY",
        HAPPYWAN_STAGING_SUPABASE_HOST=STAGING_SUPABASE_HOST,
        HAPPYWAN_STAGING_REDIS_HOST=STAGING_REDIS_HOST,
        HAPPYWAN_REDIS_URL=redis_url,
        HAPPYWAN_QUEUE_NAME=happywan_frame_queue,
    )
    os.environ.pop("TOAPIS_HAPPYWAN_KEY", None)
    os.environ["NABEX_STAGE_TOAPIS_REDIS_URL"] = redis_url
    for name in ("KIE_API_TOKEN", "KIE_API_KEY", "KIE_AI_API_KEY", "TOAPIS_SEEDANCE_FAST_KEY",
                 "TOAPIS_SEEDANCE25_KEY", "TOAPIS_SEEDANCE_KEY", "TOAPIS_TRIAL_KEY", "TOAPIS_STANDARD_TRIAL_KEY"):
        os.environ.pop(name, None)
    os.environ["KIE_API_BASE"] = "http://127.0.0.1:1"
    os.environ["REDIS_QUEUE_PREFIX"] = "nabex:stage:fast480:acceptance"
    os.environ["WORKSPACE_STORAGE_PUBLIC_URL"] = os.environ["SUPABASE_URL"]
    # The ordinary Telegram Seedance handler explicitly enqueues to "gen".
    # This Redis has already passed the staging-only host check above.
    os.environ["MEDIA_DOWNLOADER_ENABLED"] = "false"
    os.environ["SEEDANCE25_QUEUE_NAME"] = "stage25-acceptance-v1"
    os.environ["SEEDANCE25_TOAPIS_VIA_GEN"] = "1"
    os.environ["GEN_QUEUE_NAME"] = "gen"
    os.environ["WORKSPACE_MEDIA_QUEUE_NAME"] = "stage_toapis_standard_workspace"


async def run_worker():
    configure("srv-d8md6pjtqb8s73bugts0")
    import seedance_standard_toapis as adapter
    from fast480_stage_transport import install
    from worker_gen import GenQueueControl, WorkerActivity, consume_toapis_queues, MAX_CONCURRENCY, _handle_dubbing_job
    from video_dubbing import QUEUE_NAME as dubbing_queue

    install()
    from queue_redis import _queue_key, get_redis
    redis = await get_redis()
    for model in (adapter.FAST_MODEL, adapter.STANDARD_1080_MODEL):
        variant = adapter.PROFILES[model].variant
        await redis.set(_queue_key(f"control:seedance-{variant}-backend"), "toapis", nx=True)
    from worker_redactor import _seedance25_worker_slot
    from nano_pro_stage import consume
    from nano_pro_ui_stage import consume_ui
    for model in ("seedance25-480p", "seedance25-720p"):
        await adapter._routing_backend("toapis", model=model)
    await asyncio.gather(
        consume("site"), consume("telegram"),
        consume_ui("site"), consume_ui("telegram"), consume_ui("dedicated"),
        consume_toapis_queues(GenQueueControl(redis, "gen"), WorkerActivity(),
                              asyncio.Semaphore(MAX_CONCURRENCY)),
        adapter.consume(dubbing_queue, _handle_dubbing_job),
        _seedance25_worker_slot(1),
    )


def create_app():
    magi2_trial_key = os.getenv("TOAPIS_TRIAL_KEY", "")
    configure(STAGING_SERVICE)
    import midjourney_video_staging as midjourney_staging
    midjourney_staging.enable_prices()
    origin = "https://nabex-backend-stage.onrender.com"
    os.environ["NABEX_VIDEO_VOICEOVER_PUBLIC_URL"] = origin
    os.environ["NABEX_VIDEO_VOICEOVER_ENABLED"] = "1"
    os.environ["NABEX_VIDEO_VOICEOVER_TOKENS_PER_1000_CHARS"] = "1"
    os.environ["WORKSPACE_ALLOWED_ORIGINS"] = ",".join(filter(None, (
        os.environ.get("WORKSPACE_ALLOWED_ORIGINS"), origin,
    )))
    os.environ["NABEX_MAGI25_ENABLED"] = "1"
    os.environ["NABEX_MUSE_VIDEO2_ENABLED"] = "1"
    # Run mocked checks in a separate interpreter before accepting staging traffic.
    import subprocess
    subprocess.run([sys.executable, "-m", "unittest", "-v", "test_stage_magi2_read_recovery",
                    "test_stage_magi25_reference_pricing"], check=True)
    os.environ["NABEX_MAGI2_WORKSPACE_ENABLED"] = "1"
    os.environ["NABEX_VIDEO_DUBBING_ENABLED"] = "1"
    from fastapi import HTTPException, Request
    from pathlib import Path
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
    from app.services.workspace_account_service import get_or_create_workspace_account_for_telegram
    from app.services.workspace_auth import create_access_token, workspace_user_from_request
    from app.routers.web_workspace_api import _set_workspace_session_cookie
    from kling45_render_staging import create_app as create_existing_staging_app
    from main import (
        _ensure_state,
        _seedance_prompt_text_from_state,
        _seedance_start_generation_from_prompt,
        _verify_telegram_webapp_init_data,
        app,
        process_telegram_update,
    )
    from seedance_toapis_stage import FAILURE_PROMPT, TRIAL_PROMPTS
    from staging_trends_telegram import SECRET_HASH
    from starlette.middleware.base import BaseHTTPMiddleware

    app.include_router(create_existing_staging_app().router)
    app.add_event_handler("startup", midjourney_staging.check_prices)
    from nano_pro_stage import routes
    routes(app)
    from happywan_toapis_stage import routes as happywan_routes
    happywan_routes(app, workspace_user_from_request)
    from fastapi.staticfiles import StaticFiles
    from nano_pro_ui_stage import bind_api, TEST_PROMPT, FAIL_PROMPT
    bind_api(app)
    app.mount("/staging/image-studio", StaticFiles(directory=Path(__file__).parent / "web_workspace_frontend", html=True))
    from kling45_render_staging import _store
    from toapis_video_staging_ui import magi2_video_studio_router
    app.include_router(magi2_video_studio_router(_store(), magi2_trial_key))
    from happywan_first_frame_stage import FAIL_PROMPT as HAPPYWAN_FRAME_FAIL

    happywan_frame_prompts = {"NABEX HappyWan stage first frame", HAPPYWAN_FRAME_FAIL}
    selected_until = 0.0
    prompt_until = 0.0
    stage_origin = "https://nabex-backend-stage.onrender.com"
    consent_path = "/staging/seedance-consent"

    @app.post("/api/workspace/auth/telegram/webapp")
    @app.post("/staging/seedance-consent/session")
    async def seedance_consent_session(request: Request):
        if request.headers.get("origin") != stage_origin:
            raise HTTPException(403, "Staging origin required")
        body = await request.json()
        raw = body.get("init_data") if isinstance(body, dict) else None
        if not isinstance(raw, str) or not 1 <= len(raw) <= 12000:
            raise HTTPException(401, "Откройте форму из @NabexStageBot")
        user = _verify_telegram_webapp_init_data(raw)
        try:
            issued = int(dict(parse_qsl(raw, max_num_fields=24)).get("auth_date", "0"))
        except ValueError:
            raise HTTPException(401, "Некорректная сессия Telegram") from None
        if not user or not -30 <= time() - issued <= 900:
            raise HTTPException(401, "Откройте форму заново из @NabexStageBot")
        if str(user.get("id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
            raise HTTPException(403, "Требуется тестовый аккаунт NABEX")
        account = get_or_create_workspace_account_for_telegram(user)
        if str(account["id"]) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
            raise HTTPException(409, "Тестовый аккаунт использует другой идентификатор Workspace")
        token = create_access_token(user={**account, "linked_telegram_user_id": user["id"]}, ttl_seconds=900)
        result = {"ok": True}
        if request.url.path == "/api/workspace/auth/telegram/webapp":
            result["access_token"] = token
        response = JSONResponse(result, headers={"Cache-Control": "private, no-store"})
        _set_workspace_session_cookie(response, token)
        return response

    @app.get("/staging/fixtures/robot-stage25-{resolution}.mp4")
    def robot_fixture(resolution: str):
        if resolution not in {"480p", "720p"}:
            raise HTTPException(404)
        return FileResponse(Path(__file__).parent / "tests" / "fixtures" / f"robot-stage25-{resolution[:-1]}.mp4", media_type="video/mp4")

    @app.get("/staging/fixtures/magi2-15s-4k.mp4")
    def magi2_4k_fixture():
        path = Path(__file__).parent / "tests" / "fixtures" / "magi2-15s-4k-stage.mp4"
        return FileResponse(path, media_type="video/mp4")

    @app.get("/staging/fixtures/robot-stage25-720p.webm")
    def kling_fixture_preview():
        path = Path(__file__).parent / "tests" / "fixtures" / "robot-stage25-720.webm"
        return FileResponse(path, media_type="video/webm")

    @app.api_route("/staging/fixtures/kling3-new-download.mp4", methods=["GET", "HEAD"])
    def kling_fixture_download():
        path = Path(__file__).parent / "tests" / "fixtures" / "robot-stage25-720.mp4"
        return FileResponse(path, media_type="video/mp4", filename="kling3-new-staging.mp4",
                            headers={"Access-Control-Allow-Origin": "https://nabex-backend-stage.onrender.com"})

    @app.get("/staging/fixtures/standard-1080p.mp4")
    def standard_hd_fixture():
        path = Path(__file__).parent / "tests" / "fixtures" / "standard-1080p-stage.mp4"
        return FileResponse(path, media_type="video/mp4")

    @app.get("/staging/seedance-consent", response_class=HTMLResponse)
    def seedance_consent():
        return HTMLResponse("""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Согласия Workspace · NABEX staging</title>
<style>body{font:1rem system-ui;margin:3rem auto;padding:0 1rem;max-width:42rem}label{display:block;margin:1rem 0}button{padding:.65rem}</style>
<main><h1>Согласия Workspace</h1><p>Тестовая среда NABEX</p>
<form>
<label><input id="terms" type="checkbox" required> Принимаю <a href="https://nabex.ru/terms.html" target="_blank" rel="noopener">условия</a> и ознакомился с <a href="https://nabex.ru/privacy.html" target="_blank" rel="noopener">политикой конфиденциальности</a>.</label>
<label><input id="personal" type="checkbox" required> Даю <a href="https://nabex.ru/consent-personal-data.html" target="_blank" rel="noopener">согласие на обработку персональных данных</a>.</label>
<button disabled>Подтвердить согласия на staging</button></form><p role="status">Проверяем вход через Telegram…</p>
<section id="tests" hidden><a href="/staging/image-studio/#workspace">Открыть Image Studio</a><h2>Video Studio · Seedance</h2>
<label>Модель <select id="model"><option value="muse-video-2:5">Muse Video 2 · 720p · 5 сек. · 2 токена</option><option value="muse-video-2:10">Muse Video 2 · 720p · 10 сек. · 4 токена</option><option value="" selected>Выберите модель</option><option value="kling-3.0-new">Kling 3.0 New · 5 секунд</option><option value="seedance-kie-480p">Seedance 2.0 Fast · 480p · 4 секунды</option><option value="seedance-kie-1080p">Seedance 2.0 Standard · 1080p · 4 s</option><option value="seedance25-480p">Seedance 2.5 · 480p · 4 s</option><option value="seedance25-720p">Seedance 2.5 · 720p · 4 s</option></select></label><button type="button" data-test="failure">Проверить возврат</button>
<button type="button" data-test="video">Создать видео с роботом</button>
<p><a href="/staging/happywan">HappyWan Standard · тестовое видео</a></p>
<form id="happywan-frame"><h2>HappyWan Standard · фото → видео</h2>
<label>Первый кадр <input type="file" name="start_frame" accept="image/png,image/jpeg,image/webp" required></label>
<button name="scenario" value="ready">Получить тестовый MP4</button>
<button name="scenario" value="failure">Проверить возврат</button>
<output aria-live="polite"></output></form>
<form id="magi25-price"><h2>MAGI 2.5 · 5 секунд</h2>
<label>Видеореференс (необязательно) <input type="file" accept="video/mp4,video/quicktime" multiple></label>
<button>Создать за 7 ток.</button> <output aria-live="polite"></output></form>
<form id="magi-frame"><h2>MAGI-2</h2>
<label>Первый кадр (PNG) <input type="file" name="start_frame" accept="image/png" required></label>
<button>Отправить кадр в тестовую очередь</button><output></output></form>
<label>ID готовой заявки Kling <input id="kling-result" type="text" maxlength="36"></label>
<button type="button" id="open-kling-result">Открыть готовый Kling</button>
<a id="download-kling-result" download hidden>Скачать MP4</a>
<p id="generation" aria-live="polite"></p><video controls playsinline hidden style="width:100%"></video>
<a id="voiceover-result" hidden>Озвучить это видео</a></section></main>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script>
const statusBox = document.querySelector('[role=status]');
const submit = document.querySelector('button');
const voiceoverResult = document.querySelector('#voiceover-result');
function showVoiceoverResult(generationId) {
  voiceoverResult.href = '/workspace/video-editor-v2?' + new URLSearchParams({mode:'voiceover', generation_id:generationId});
  voiceoverResult.hidden = false;
}
async function playKlingFixture(generationId) {
  const url = '/api/workspace/history/'+encodeURIComponent(generationId)+'/download';
  const response = await fetch(url);
  if (!response.ok) throw Error('MP4 недоступен ('+response.status+').');
  const bytes = await response.arrayBuffer();
  if (bytes.byteLength < 8 || new TextDecoder().decode(bytes.slice(4, 8)) !== 'ftyp') {
    throw Error('Сайт не вернул файл MP4.');
  }
  const download = document.querySelector('#download-kling-result');
  download.href = url;
  download.hidden = false;
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  const fixtureSha256 = 'ef0c5e4dfe281efc72a5e9cc3c0ff4d456f7012ab0f7c1d3a920382237709370';
  const isFixture = sha256 === fixtureSha256;
  download.onclick = null;
  const app = window.Telegram?.WebApp;
  if (isFixture && app?.initData && app.isVersionAtLeast('8.0') && typeof app.downloadFile === 'function') {
    download.onclick = event => {
      event.preventDefault();
      app.downloadFile({
        url: new URL('/staging/fixtures/kling3-new-download.mp4', location.origin).href,
        file_name: generationId+'.mp4'
      });
    };
  }
  const player = document.querySelector('#tests video');
  if (player.src.startsWith('blob:')) URL.revokeObjectURL(player.src);
  // Telegram Desktop can reject H.264. Play the transcode only for the exact source.
  player.src = isFixture
    ? '/staging/fixtures/robot-stage25-720p.webm'
    : URL.createObjectURL(new Blob([bytes], {type:'video/mp4'}));
  player.hidden = false;
  player.load();
  showVoiceoverResult(generationId);
}
document.querySelector('#open-kling-result').addEventListener('click', async () => {
    voiceoverResult.hidden = true;
    const klingReceipt = document.querySelector('#kling-result').value.trim();
    const status = document.querySelector('#generation');
    if (!/^[0-9a-f-]{36}$/i.test(klingReceipt)) {
      status.textContent = 'Введите ID готовой заявки Kling.';
      return;
    }
    try {
      const response = await fetch('/api/workspace/history/'+encodeURIComponent(klingReceipt), {cache:'no-store'});
      if (!response.ok) throw Error('Заявка недоступна ('+response.status+').');
      const {item} = await response.json();
      if (item?.model !== 'kling-3.0-new' || item?.status !== 'completed') throw Error('Ролик Kling не готов.');
      await playKlingFixture(klingReceipt);
      status.textContent = klingReceipt+' · completed';
    } catch(error) { status.textContent = error.message; }
});
document.querySelector('#happywan-frame').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const out = form.querySelector('output');
  const fields = new FormData(form);
  const failure = event.submitter.value === 'failure';
  for (const [key, value] of Object.entries({
    provider:'happywan', model:'happywan/video', mode:'image_to_video',
    prompt: failure ? 'NABEX HappyWan stage reject first frame' : 'NABEX HappyWan stage first frame',
    duration:'5', resolution:'720P', aspect_ratio:'adaptive', max_tokens:'100',
    client_request_id:crypto.randomUUID()
  })) fields.set(key, value);
  for (const button of form.querySelectorAll('button')) button.disabled = true;
  out.textContent = 'Загружаем первый кадр…';
  try {
    const response = await fetch('/api/workspace/video/run', {method:'POST', body:fields});
    const job = await response.json();
    if (!response.ok || !job.generation_id) throw Error(JSON.stringify(job.detail || 'Заявка не принята'));
    out.textContent = 'Заявка принята. Ждём результат…';
    for (let attempt = 0; attempt < 90; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      const status = await fetch('/api/workspace/history/' + encodeURIComponent(job.generation_id));
      const body = await status.json();
      if (!status.ok) throw Error('Не удалось прочитать статус');
      const row = body.item || body.generation || body;
      if (row.status === 'failed') { out.textContent = 'Заглушка отклонила заявку.'; return; }
      if (row.status === 'completed' && row.video_url) {
        const link = document.createElement('a');
        link.href = row.video_url;
        link.textContent = 'Открыть MP4';
        out.replaceChildren(link);
        return;
      }
    }
    out.textContent = 'Заявка принята. Статус ещё уточняется.';
  } catch (error) {
    out.textContent = error.message;
  } finally {
    for (const button of form.querySelectorAll('button')) button.disabled = false;
  }
});
const openHappyWan = new URLSearchParams(location.search).get('flow') === 'happywan';
function showTests(message) {
  if (openHappyWan) {
    location.replace('/staging/happywan');
    return;
  }
  document.querySelector('#tests').hidden = false;
  statusBox.textContent = message;
}
(async () => {
  const app = window.Telegram?.WebApp;
  if (!app?.initData) {
    const session = await fetch('/api/workspace/legal/status', {cache:'no-store'});
    if (session.ok && (await session.json()).legal_status?.complete) {
      document.querySelector('form').hidden = true;
      showTests('Тестовая сессия Video Studio');
      return;
    }
    statusBox.textContent = 'Откройте @NabexStageBot, отправьте /seedance_consent и нажмите кнопку в его ответе.';
    return;
  }
  app.ready();
  try {
    const response = await fetch('/staging/seedance-consent/session', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({init_data:app.initData})
    });
    if (!response.ok) throw Error('Вход через тестового бота не завершён. Код ответа '+response.status+'.');
    const current = await fetch('/api/workspace/legal/status', {cache:'no-store'});
    if (current.ok && (await current.json()).legal_status?.complete) {
      document.querySelector('form').hidden = true;
      showTests('Вход выполнен. Согласия подтверждены.');
      return;
    }
    statusBox.textContent = 'Вход выполнен. Отметьте оба согласия и подтвердите.';
    submit.disabled = false;
  } catch (error) {statusBox.textContent = error.message;}
})();
document.querySelector('form').addEventListener('submit', async event => {
  event.preventDefault();
  const status = document.querySelector('[role=status]');
  const button = event.currentTarget.querySelector('button');
  button.disabled = true;
  try {
    const response = await fetch('/api/workspace/legal/accept-current', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({terms_accepted:document.querySelector('#terms').checked, personal_data_accepted:document.querySelector('#personal').checked})
    });
    const data = await response.json();
    if (!response.ok || !data.legal_status?.complete) throw Error('Согласия не сохранены. Код ответа '+response.status+'.');
    showTests('Согласия сохранены в тестовой базе NABEX.');
  } catch (error) { status.textContent = error.message; button.disabled = false; }
});
const magiForm = document.querySelector('#magi25-price');
const magiFiles = magiForm.querySelector('input');
const magiButton = magiForm.querySelector('button');
const magiStatus = magiForm.querySelector('output');
let quoteSequence = 0, magiPrice = 7;
function videoLengthMs(file) {
  return new Promise((resolve,reject) => {
    const url = URL.createObjectURL(file), video = document.createElement('video');
    const timer = setTimeout(() => finish(NaN), 10000);
    function finish(seconds) {
      clearTimeout(timer);
      video.onloadedmetadata = video.onerror = null;
      URL.revokeObjectURL(url);
      if (Number.isFinite(seconds) && seconds > 0) resolve(Math.ceil(seconds * 1000));
      else reject(new Error('Не удалось определить длительность видео.'));
    }
    video.onloadedmetadata = () => finish(video.duration);
    video.onerror = () => finish(NaN);
    video.preload = 'metadata';
    video.src = url;
  });
}
magiFiles.onchange = async () => {
  const sequence = ++quoteSequence;
  magiPrice = null;
  magiButton.disabled = true;
  magiButton.textContent = 'Считаем стоимость…';
  magiStatus.textContent = '';
  try {
    const lengths = await Promise.all(Array.from(magiFiles.files, videoLengthMs));
    if (sequence !== quoteSequence) return;
    magiPrice = 7 + Math.ceil(7 * 50 * lengths.reduce((a,b) => a+b,0) / 360000);
    magiButton.textContent = 'Создать за ' + magiPrice + ' ток.';
    magiButton.disabled = false;
  } catch (error) { if (sequence === quoteSequence) magiStatus.textContent = error.message; }
};
magiForm.onsubmit = async event => {
  event.preventDefault();
  if (magiPrice === null || magiButton.disabled) return;
  magiButton.disabled = magiFiles.disabled = true;
  const fields = new FormData();
  for (const file of magiFiles.files) fields.append('reference_videos',file);
  for (const [key,value] of Object.entries({provider:'magi2', model:'magi-2.5', duration:'5',
    resolution:'1080p', mode:magiFiles.files.length?'omni_reference':'text_to_video',
    aspect_ratio:'9:16', prompt:'NABEX MAGI25 ROBOT', max_tokens:String(magiPrice),
    client_request_id:crypto.randomUUID()})) fields.set(key,value);
  try {
    const response = await fetch('/api/workspace/video/run',{method:'POST',body:fields});
    const data = await response.json();
    if (!response.ok) throw Error(data.detail);
    magiStatus.textContent = 'Заявка ' + data.generation_id + ' · ' + data.cost_tokens + ' ток.';
  } catch (error) { magiStatus.textContent = error.message; }
  finally { magiButton.disabled = magiFiles.disabled = false; }
};
document.querySelector('#magi-frame').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button');
  button.disabled = true;
  try {
    const fields = new FormData(form);
    for (const [key,value] of Object.entries({provider:'magi2',model:'magi-2',mode:'image_to_video',
      prompt:'MAGI-2 STAGING FIRST FRAME',duration:'5',resolution:'1080p',aspect_ratio:'9:16',
      max_tokens:'15',client_request_id:crypto.randomUUID()})) fields.set(key,value);
    const resp = await fetch('/api/workspace/video/run',{method:'POST',body:fields});
    const job = await resp.json();
    if (!resp.ok || !job.generation_id) throw Error(job.detail || 'Не удалось загрузить кадр.');
    form.querySelector('output').textContent = 'Заявка принята: '+job.generation_id;
  } catch(error) { form.querySelector('output').textContent = error.message; }
  finally { button.disabled = false; }
});
document.querySelector('#tests').addEventListener('click', async event => {
  const intent = event.target.dataset.test;
  if (!intent || !document.querySelector('#model').value) return;
  const controls = [...document.querySelectorAll('#tests button')];
  controls.forEach(button => button.disabled = true);
  voiceoverResult.hidden = true;
  const status = document.querySelector('#generation');
  status.textContent = 'Отправляем задачу…';
  try {
    const model = document.querySelector('#model').value;
    const is25 = model.startsWith('seedance25-');
    const kling = model === 'kling-3.0-new';
    if (kling && intent !== 'video') throw Error('Для Kling доступна проверка восстановления.');
    const hd = document.querySelector('#model').value === 'seedance-kie-1080p';
    const museDuration = model.startsWith('muse-video-2:') ? Number(model.split(':')[1]) : 0;
    const intentId = crypto.randomUUID();
    const fields = museDuration ? new URLSearchParams({
      provider:'magi2',model:'muse-video-2',mode:'text_to_video',
      prompt:intent==='video'?'NABEX MUSE ROBOT':'NABEX MUSE FAILURE',
      duration:String(museDuration),resolution:'720p',aspect_ratio:'9:16',
      max_tokens:String(museDuration === 5 ? 2 : 4),client_request_id:intentId,
    }) : new URLSearchParams({
      provider:kling?'kling':is25?'seedance25':'seedance_kie',model,mode:'text_to_video',
      prompt:kling?'nabex kling restart robot':intent==='video'?'nabex fast website robot':'nabex fast simulated failure',
      duration:kling?'5':'4',resolution:kling?'std':model.split('-').pop(),aspect_ratio:'16:9',max_tokens:kling||is25||hd?'30':'6',client_request_id:crypto.randomUUID()
    });
    const response = await fetch('/api/workspace/video/run',{method:'POST',body:fields});
    const job = await response.json();
    if (!response.ok || !job.generation_id) throw Error('Заявка не принята ('+response.status+').');
    for (let i=0;i<150;i++) {
      await new Promise(resolve=>setTimeout(resolve,4000));
      const check = await fetch('/api/workspace/history/'+encodeURIComponent(job.generation_id),{cache:'no-store'});
      if (!check.ok) continue;
      const result = await check.json();
      const item = result.item || result;
      status.textContent = job.generation_id+' · '+item.status;
      if (item.status==='failed') return;
      if (item.status==='completed') {
        if (kling) {
          await playKlingFixture(job.generation_id);
          return;
        }
        showVoiceoverResult(job.generation_id);
        const player=document.querySelector('video');
        player.src='/api/workspace/history/'+encodeURIComponent(job.generation_id)+'/download';
        player.hidden=false;
        return;
      }
    }
    status.textContent = job.generation_id+' · дождитесь завершения задачи в журнале.';
  } catch(error) { status.textContent=error.message; }
  finally { controls.forEach(button=>button.disabled=false); }
});
</script></html>""", headers={"Cache-Control": "private, no-store"})

    def allowed_telegram_update(update):
        nonlocal selected_until, prompt_until
        callback = update.get("callback_query") or {}
        if callback:
            user = callback.get("from") or {}
            chat = (callback.get("message") or {}).get("chat") or {}
            if (
                str(user.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                and chat.get("type") == "private" and chat.get("id") == user.get("id")
                and (callback.get("data") in {"seedance_prompt:done", "seedance_refs:done"}
                     or str(callback.get("data") or "").startswith("seedance25_confirm:run"))
            ):
                uid = int(user["id"])
                state = _ensure_state(uid, uid)
                flow = state.get("seedance_settings") or {}
                if flow.get("provider_kind") == "happywan" and flow.get("happywan_mode") == "image":
                    return len((state.get("seedance_i2v") or {}).get("image_file_ids") or []) == 1
            allowed = (
                str(user.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                and chat.get("type") == "private"
                and str(chat.get("id")) == str(user.get("id"))
                and (not str(callback.get("data") or "").startswith("nbpn:") or _ensure_state(int(user["id"]), int(user["id"])).get("mode") == "nano_banana_pro_new")
                and (callback.get("data") == "seedance_prompt:done" or str(callback.get("data") or "").startswith(("seedance25_confirm:run:", "nbpn:res:", "nbpn:aspect:", "dub:")))
                and (str(callback.get("data") or "").startswith(("nbpn:", "dub:")) or monotonic() < prompt_until)
            )
            if allowed and callback.get("data") != "seedance_prompt:done" and not str(callback.get("data") or "").startswith("dub:"):
                prompt_until = 0.0
                selected_until = 0.0
            return allowed
        message = update.get("message") or {}
        user = message.get("from") or {}
        chat = message.get("chat") or {}
        if str(user.get("id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"] or chat.get("type") != "private":
            return False
        text = str(message.get("text") or "").strip().casefold()
        if chat.get("id") == user.get("id"):
            uid = int(user["id"])
            if text in {"/happywan_frame", "/happywan_frame@nabexstagebot"}:
                message.pop("text", None)
                message["web_app_data"] = {"data": json.dumps({
                    "type": "happywan_settings", "provider": "happywan", "flow": "image",
                    "duration": 5, "resolution": "720P", "aspect_ratio": "adaptive",
                })}
                return True
            state = _ensure_state(uid, uid)
            flow = state.get("seedance_settings") or {}
            if flow.get("provider_kind") == "happywan" and flow.get("happywan_mode") == "image":
                prompt = message.get("caption") or message.get("text") or ""
                images = (state.get("seedance_i2v") or {}).get("image_file_ids") or []
                if message.get("photo") or message.get("document"):
                    return not images and (not prompt or prompt in happywan_frame_prompts)
                if prompt in happywan_frame_prompts:
                    return len(images) == 1
        if text == "/kling_new_stage":
            message.pop("text", None)
            message["web_app_data"] = {"data": json.dumps({
                "type": "kling3_kie_settings", "mode": "std", "duration": 5,
                "gen_mode": "text_to_video", "aspect_ratio": "16:9",
            })}
            return str(chat.get("id")) == str(user.get("id"))
        if text == "nabex kling restart robot" and str(chat.get("id")) == str(user.get("id")):
            uid = int(user["id"])
            return _ensure_state(uid, uid).get("mode") == "kling3_kie_wait_prompt"
        if str(chat.get("id")) == str(user.get("id")) and (
            text in {"/translate_video", "/start translate_video", "/voiceover"}
            or ((message.get("video") or message.get("document")) and str((message.get("reply_to_message") or {}).get("text") or "").startswith("Перевести видео · "))
        ):
            return True
        if text in {"/seedance_fast", "/seedance_1080", "/seedance25_480", "/seedance25_720"}:
            is25 = text.startswith("/seedance25_")
            message.pop("text", None)
            message["web_app_data"] = {"data": json.dumps({
                "type": "seedance_settings",
                "provider": "seedance25" if is25 else "seedance_kie",
                "seedance_model": f"seedance25-{text[-3:]}p" if is25 else "seedance-kie-1080p" if text == "/seedance_1080" else "seedance-kie-480p",
                "flow": "text",
                "duration": 4,
                "aspect_ratio": "16:9",
            })}
            selected_until = monotonic() + 300
            prompt_until = 0.0
            return True
        if text in (FAILURE_PROMPT, "nabex fast telegram robot"):
            if monotonic() < selected_until:
                prompt_until = selected_until
                return True
            return False
        try:
            selection = json.loads((message.get("web_app_data") or {}).get("data") or "{}")
        except (TypeError, ValueError):
            return False
        if isinstance(selection, dict) and selection.get("action") in {"open_video_dubbing", "open_video_voiceover"}:
            return str(chat.get("id")) == str(user.get("id"))
        allowed = (
            isinstance(selection, dict)
            and selection.get("type") == "seedance_settings"
            and selection.get("provider") == "seedance_kie"
            and selection.get("seedance_model") in {"seedance-kie-480p", "seedance-kie-1080p"}
            and selection.get("flow") == "text"
            and str(selection.get("duration")) == "4"
        )
        if allowed:
            selected_until = monotonic() + 300
            prompt_until = 0.0
        return allowed

    async def restrict(request: Request, call_next):
        nonlocal selected_until, prompt_until
        path = request.url.path
        if request.method == "GET" and (path == "/workspace/video-editor-v2" or path.startswith("/workspace/video-editor-v2/")):
            return await call_next(request)
        if path == "/api/workspace/auth/telegram/webapp" and request.method == "POST":
            return await call_next(request)
        if path.startswith("/api/video-editor-v2/") or (
            path.startswith("/api/workspace/history/") and request.method == "GET"
        ):
            user = workspace_user_from_request(request)
            if not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                return JSONResponse({"detail": "Staging pilot required"}, status_code=403)
            if request.method != "GET" and request.headers.get("origin") != stage_origin:
                return JSONResponse({"detail": "Staging origin required"}, status_code=403)
            return await call_next(request)
        if path == "/staging/fixtures/kling3-new-download.mp4" and request.method in {"GET", "HEAD"}:
            return await call_next(request)
        if request.method in {"GET", "HEAD"} and path.rpartition("/")[0] == "/api/workspace" + DOWNLOAD_ROUTE:
            return await call_next(request)
        if request.method == "GET" and path in {"/webapp/kling", "/api/workspace/video/dubbing/options"}:
            return await call_next(request)
        if path == "/api/workspace/balance" or path.startswith("/api/workspace/video/dubbing/"):
            user = workspace_user_from_request(request)
            if not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                return JSONResponse({"detail": "Staging pilot required"}, status_code=403)
            if request.method == "POST" and request.headers.get("origin") != stage_origin:
                return JSONResponse({"detail": "Staging origin required"}, status_code=403)
            return await call_next(request)
        if path == "/api/workspace/image/run" and request.method == "POST":
            user = workspace_user_from_request(request)
            if not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"] or request.headers.get("origin") != stage_origin:
                return JSONResponse({"detail": "Staging pilot required"}, status_code=403)
            await request.body()
            form = await request.form()
            if (form.get("provider") != "nano_banana_pro_new" or form.get("mode") != "text_to_image"
                    or form.get("prompt") not in {TEST_PROMPT, FAIL_PROMPT} or form.get("resolution") not in {"1K","2K","4K"}):
                return JSONResponse({"detail":"Nano Pro staging fixture required"}, status_code=400)
            return await call_next(request)
        if request.method == "GET" and (path == "/api/workspace/me" or path.startswith("/api/workspace/image/history")):
            return await call_next(request)
        if path.startswith("/staging/") and request.method != "GET" and path not in {
            "/staging/seedance-consent/session", "/staging/telegram/trends", "/staging/nano-pro/run",
            "/staging/happywan/quote", "/staging/happywan/run/success", "/staging/happywan/run/failure",
        }:
            return JSONResponse({"detail": "Fixture-only staging session"}, status_code=403)
        if path == "/staging/nano-pro/run" and request.method == "POST":
            user = workspace_user_from_request(request)
            if request.headers.get("origin") != stage_origin or not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                return JSONResponse({"detail": "Pilot required"}, status_code=403)
            from nano_pro_stage import CASES, enqueue
            case = str(request.query_params.get("case", ""))
            if case not in CASES:
                return JSONResponse({"detail": "Unknown fixture"}, status_code=400)
            return JSONResponse({"id": await enqueue("site", case)})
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
                midjourney_response = await midjourney_staging.handle(update, os.environ['KLING45_PILOT_TELEGRAM_ID'])
                if midjourney_response is not None:
                    return JSONResponse(midjourney_response)
                message = update.get("message") or {}
                sender = message.get("from") or {}
                chat = message.get("chat") or {}
                command = str(message.get("text") or "").strip().casefold()
                pilot = (
                    chat.get("type") == "private"
                    and str(chat.get("id")) == str(sender.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                )
                callback = update.get("callback_query") or {}
                if str(callback.get("data") or "").startswith("video_review:"):
                    from main import ADMIN_IDS, tg_answer_callback_query, tg_send_message
                    from staging_kie_video_review import handle_callback

                    sender = callback.get("from") or {}
                    callback_chat = (callback.get("message") or {}).get("chat") or {}
                    if callback.get("id"):
                        await tg_answer_callback_query(str(callback["id"]))
                    await handle_callback(
                        str(callback["data"]), user_id=int(sender.get("id") or 0),
                        chat_id=int(callback_chat.get("id") or 0), chat_type=callback_chat.get("type"),
                        admin_ids=ADMIN_IDS, send_message=tg_send_message,
                    )
                    return JSONResponse({"ok": True})
                actor = (callback or message).get("from") or {}
                magi_chat_info = (callback.get("message") or message).get("chat") or {}
                if (str(actor.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                        and magi_chat_info.get("type") == "private" and magi_chat_info.get("id") == actor.get("id")):
                    from main import tg_send_message
                    from magi25_stage import magi2_telegram as magi_chat
                    web_data = (message.get("web_app_data") or {}).get("data")
                    try:
                        settings = json.loads(web_data) if isinstance(web_data, str) else None
                    except ValueError:
                        settings = None
                    muse_selection = isinstance(settings, dict) and settings.get("action") == "open_muse_video2"
                    reply = message.get("reply_to_message") or {}
                    muse_reply = ((reply.get("from") or {}).get("is_bot") and str(reply.get("text") or "").startswith(magi_chat._MUSE_PROMPT_PREFIX)
                                  and message.get("text") in {"NABEX MUSE ROBOT", "NABEX MUSE FAILURE"})
                    magi25_selection = (isinstance(settings, dict) and settings.get("action") == "open_magi2"
                                        and settings.get("model") == "magi-2.5")
                    magi25_reply = ((reply.get("from") or {}).get("is_bot")
                                    and str(reply.get("text") or "").startswith(magi_chat._PROMPT_PREFIX_25)
                                    and (message.get("text") or message.get("caption")) in {"NABEX MAGI25 ROBOT", "NABEX MAGI25 FAILURE"})
                    if (magi25_selection or magi25_reply or muse_selection or muse_reply or (message.get("text") or message.get("caption")) in {
                        "/start muse2", "/muse2", "/muse2 5 NABEX MUSE ROBOT", "/muse2 10 NABEX MUSE ROBOT",
                        "/muse2 5 NABEX MUSE FAILURE", "/muse2 10 NABEX MUSE FAILURE",
                        "/magi25", "/magi25 5 NABEX MAGI25 ROBOT", "/magi25 5 NABEX MAGI25 FAILURE",
                        "/magi2 15 4K NABEX MAGI2 OFFLINE 4K",
                        "/magi2 15 4K NABEX MAGI2 OFFLINE 4K FAILURE",
                    }) and not message.get("photo"):
                        await magi_chat.handle_message(message, tg_send_message)
                        return JSONResponse({"ok": True})
                    import re
                    confirmation = re.fullmatch(r"magi2:run:([0-9a-f]{32})", str(callback.get("data", "")))
                    if confirmation:
                        from queue_redis import get_redis
                        client = await get_redis()
                        value = await client.get(magi_chat._draft_key(actor["id"], confirmation[1]))
                        draft = json.loads(value) if value else {}
                        fixture = (draft.get("model", "magi-2"), draft.get("duration"), draft.get("resolution"), draft.get("prompt"))
                        if not draft.get("photo") and fixture in {
                            ("muse-video-2", 5, "720p", "NABEX MUSE ROBOT"),
                            ("muse-video-2", 10, "720p", "NABEX MUSE ROBOT"),
                            ("muse-video-2", 5, "720p", "NABEX MUSE FAILURE"),
                            ("muse-video-2", 10, "720p", "NABEX MUSE FAILURE"),
                            ("magi-2.5", 5, "1080p", "NABEX MAGI25 ROBOT"),
                            ("magi-2.5", 5, "720p", "NABEX MAGI25 ROBOT"),
                            ("magi-2.5", 5, "4K", "NABEX MAGI25 ROBOT"),
                            ("magi-2.5", 5, "1080p", "NABEX MAGI25 FAILURE"),
                            ("magi-2", 15, "4K", "NABEX MAGI2 OFFLINE 4K"),
                            ("magi-2", 15, "4K", "NABEX MAGI2 OFFLINE 4K FAILURE"),
                        }:
                            await magi_chat.handle_callback(callback, tg_send_message, None)
                            return JSONResponse({"ok": True})
                if pilot and command in {"/happywan", "/happywan_refund"}:
                    from happywan_toapis_stage import enqueue as enqueue_happywan
                    await enqueue_happywan("telegram", "success" if command == "/happywan" else "failure")
                    return JSONResponse({"method":"sendMessage","chat_id":chat["id"],"text":"Тестовая заявка HappyWan принята."})
                if pilot and command.startswith("/nano_pro "):
                    from nano_pro_stage import CASES, enqueue
                    case = command.split(" ", 1)[1].upper()
                    if case == "FAILURE":
                        case = "failure"
                    if case in CASES:
                        await enqueue("telegram", case)
                    return JSONResponse({"ok": True})
                if pilot and message.get("text") in {"🍌 Nano Banana Pro - NEW", "Nano Banana Pro - NEW", TEST_PROMPT, FAIL_PROMPT}:
                    if message.get("text") in {TEST_PROMPT, FAIL_PROMPT} and _ensure_state(int(sender["id"]),int(sender["id"])).get("mode") != "nano_banana_pro_new":
                        return JSONResponse({"ok": True})
                    return JSONResponse(await process_telegram_update(update))
                if pilot and command == "/nano_menu":
                    return JSONResponse({"method":"sendMessage","chat_id":chat["id"],"text":"Выберите модель",
                                         "reply_markup":{"keyboard":[["🍌 Nano Banana Pro - NEW"]],"resize_keyboard":True}})
                if pilot and command.startswith("/voiceover_result "):
                    from uuid import UUID
                    from app.services.video_editor_service import get_workspace_generation_row
                    try:
                        generation_id = str(UUID(command.split(maxsplit=1)[1]))
                    except ValueError:
                        return JSONResponse({"ok": True})
                    row = get_workspace_generation_row(int(sender["id"]), generation_id)
                    if not row or row.get("status") != "completed":
                        return JSONResponse({"ok": True})
                    from app.routers.web_workspace_api import _serialize_workspace_generation
                    video = _serialize_workspace_generation(row).get("video_url")
                    if not video:
                        return JSONResponse({"ok": True})
                    return JSONResponse({"method": "sendVideo", "chat_id": chat["id"], "video": video,
                                         "caption": "Готовый ролик · NABEX staging",
                                         "reply_markup": {"inline_keyboard": [[{
                                             "text": "Озвучить это видео",
                                             "web_app": {"url": stage_origin + "/workspace/video-editor-v2?mode=voiceover&generation_id=" + generation_id},
                                         }]]}})
                if pilot and command == "/dubbing_menu":
                    return JSONResponse({"method": "sendMessage", "chat_id": chat["id"], "text": "Откройте «Видео будущего» для теста перевода.",
                                         "reply_markup": {"keyboard": [[{"text": "🎬 Видео будущего", "web_app": {"url": stage_origin + "/webapp/kling"}}]], "resize_keyboard": True}})
                if command == "/seedance_run" and pilot and monotonic() < prompt_until:
                    uid = int(sender["id"])
                    state = _ensure_state(uid, uid)
                    settings = state.get("seedance_settings") or {}
                    prompt = _seedance_prompt_text_from_state(state)
                    prompt_until = selected_until = 0.0
                    if (
                        state.get("mode") == "seedance_t2v"
                        and settings.get("provider_kind") == "seedance_kie"
                        and settings.get("seedance_model") in {"seedance-kie-480p", "seedance-kie-1080p"}
                        and settings.get("duration") == 4
                        and prompt in {FAILURE_PROMPT, "nabex fast telegram robot"}
                    ):
                        return JSONResponse(await _seedance_start_generation_from_prompt(uid, uid, state, prompt))
                    return JSONResponse({"ok": True})
                happywan_entry = command in {"/happywan_confirm", "/happywan_confirm@nabexstagebot"}
                if pilot and (command == "/seedance_consent" or happywan_entry):
                    return JSONResponse({
                        "method": "sendMessage", "chat_id": chat["id"],
                        "text": "Откройте тестовую форму HappyWan." if happywan_entry else "Откройте форму согласий для теста NABEX.",
                        "reply_markup": {"inline_keyboard": [[{
                            "text": "Открыть HappyWan" if happywan_entry else "Открыть форму согласий",
                            "web_app": {"url": stage_origin + consent_path + ("?flow=happywan" if happywan_entry else "")},
                        }]]},
                    })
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
            if form.get("provider") == "happywan":
                fields = {"provider", "model", "mode", "prompt", "duration", "resolution", "aspect_ratio",
                          "max_tokens", "start_frame", "client_request_id"}
                if (request.headers.get("origin") == stage_origin and set(form) <= fields
                    and form.get("model") == "happywan/video" and form.get("mode") == "image_to_video"
                    and form.get("duration") == "5" and form.get("resolution") == "720P"
                    and form.get("aspect_ratio") == "adaptive" and form.get("prompt") in happywan_frame_prompts
                    and len(form.getlist("start_frame")) == 1 and hasattr(form.get("start_frame"), "read")):
                    return await call_next(request)
                return JSONResponse({"detail": "Тест HappyWan принимает один первый кадр, 720p и 5 секунд."}, status_code=422)
            if (form.get("provider"), form.get("model")) == ("kling", "kling-3.0-new"):
                fields = {"provider", "model", "mode", "prompt", "duration", "resolution",
                          "aspect_ratio", "max_tokens", "client_request_id"}
                if (set(form) <= fields and form.get("mode") == "text_to_video"
                        and str(form.get("duration")) == "5" and form.get("resolution") == "std"
                        and prompt == "nabex kling restart robot"):
                    return await call_next(request)
                return JSONResponse({"detail": "Kling staging fixture required"}, status_code=400)
            if form.get("provider") == "magi2" and form.get("model") == "muse-video-2":
                if (request.headers.get("origin") != stage_origin
                        or form.get("duration") not in {"5", "10"}
                        or form.get("resolution") != "720p" or form.get("mode") != "text_to_video"
                        or form.get("prompt") not in {"NABEX MUSE ROBOT", "NABEX MUSE FAILURE"}):
                    return JSONResponse({"detail": "Unsupported Muse Video 2 fixture"}, status_code=422)
                from magi25_stage.magi2_workspace import submit
                try:
                    return JSONResponse(await submit(form, int(user["telegram_user_id"])))
                except HTTPException as exc:
                    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            if form.get("provider") == "magi2" and form.get("model") == "magi-2.5":
                if (request.headers.get("origin") != stage_origin or form.get("duration") != "5"
                        or form.get("resolution") not in {"1080p", "720p", "4K"} or form.get("mode") not in {"text_to_video", "omni_reference"}
                        or form.get("prompt") not in {"NABEX MAGI25 ROBOT", "NABEX MAGI25 FAILURE"}):
                    return JSONResponse({"detail":"Unsupported MAGI-2.5 fixture"}, status_code=422)
                from magi25_stage.magi2_workspace import submit
                try:
                    return JSONResponse(await submit(form, int(user["telegram_user_id"])))
                except HTTPException as exc:
                    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            if (form.get("provider"), form.get("model"), form.get("mode"), prompt) == (
                "magi2", "magi-2", "image_to_video", "magi-2 staging first frame"
            ):
                if (form.get("duration"), form.get("resolution"), form.get("aspect_ratio")) != ("5", "1080p", "9:16"):
                    return JSONResponse({"detail": "Unsupported MAGI-2 fixture"}, status_code=422)
                return await call_next(request)
            if (
                (form.get("provider"), form.get("model")) not in {("seedance_kie","seedance-kie-480p"), ("seedance_kie","seedance-kie-1080p"), ("seedance25","seedance25-480p"), ("seedance25","seedance25-720p")}
                or form.get("mode") != "text_to_video" or str(form.get("duration")) != "4"
                or (TRIAL_PROMPTS.get(prompt) != "website" and prompt != FAILURE_PROMPT)
            ):
                return JSONResponse({"detail": "Seedance Fast mock fixture required"}, status_code=400)
            return await call_next(request)
        if path == f"/webhook/{os.environ['WEBHOOK_SECRET']}" and request.method == "POST":
            if allowed_telegram_update(await request.json()):
                return await call_next(request)
            return JSONResponse({"ok": True})
        if path == "/api/workspace/legal/status" or path.startswith("/api/workspace/history/"):
            user = workspace_user_from_request(request)
            if request.method != "GET" or not user or str(user.get("telegram_user_id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"]:
                return JSONResponse({"detail": "Staging account required"}, status_code=403)
            return await call_next(request)
        if path in {"/health", "/api/workspace/auth/telegram"} or path.startswith(("/api/workspace/video/job/", "/staging/")):
            return await call_next(request)
        return JSONResponse({"detail": "Staging route unavailable"}, status_code=404)

    app.add_middleware(BaseHTTPMiddleware, dispatch=restrict)
    return app


if __name__ == "__main__":
    asyncio.run(run_worker())
