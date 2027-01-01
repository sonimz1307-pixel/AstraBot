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
    import tempfile
    from pathlib import Path
    from uuid import NAMESPACE_URL, uuid4, uuid5
    import video_voiceover as voiceover
    from app.services.eleven_tts import _created_task_id

    voiceover_stage_files = tempfile.TemporaryDirectory(prefix="nabex-stage-voiceover-")
    voiceover_audio = str(Path(voiceover_stage_files.name) / "speech.mp3")
    audio_fixture = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "1", voiceover_audio,
    )
    if await audio_fixture.wait():
        raise RuntimeError("Unable to build staging voiceover fixture")
    os.environ["NABEX_VIDEO_VOICEOVER_PROVIDER"] = "stub"
    os.environ["NABEX_VIDEO_VOICEOVER_STUB_AUDIO"] = voiceover_audio
    os.environ["NABEX_VIDEO_VOICEOVER_PUBLIC_URL"] = "https://nabex-backend-stage.onrender.com"
    os.environ.setdefault("NABEX_VIDEO_VOICEOVER_CALLBACK_SECRET", os.environ["TELEGRAM_BOT_TOKEN"])
    instance = uuid4().hex
    voiceover_fixture_user = 8800000000600154
    rejected_fixture = "NABEX VOICEOVER REJECT-CREATE-V3"
    resumed_fixture = "NABEX VOICEOVER RESUME-LOGIN-V3"

    def prepare_audio_bucket():
        storage = voiceover.supabase.storage
        existing = next((bucket for bucket in storage.list_buckets() if bucket.id == voiceover.AUDIO_BUCKET), None)
        if existing is None:
            storage.create_bucket(voiceover.AUDIO_BUCKET, options={
                "public": False, "allowed_mime_types": ["audio/mpeg"], "file_size_limit": 10 * 1024 * 1024,
            })
        elif existing.public or "audio/mpeg" not in (existing.allowed_mime_types or []):
            raise RuntimeError("Staging voiceover requires a private MP3 bucket")

    async def consume_voiceover():
        from queue_redis import get_redis
        from seedance_standard_toapis import consume

        await asyncio.to_thread(prepare_audio_bucket)
        redis = await get_redis(voiceover.QUEUE)
        synthesize = voiceover._synthesize

        async def stage_synthesis(row, **kwargs):
            if row["user_id"] == voiceover_fixture_user and row["text"] == rejected_fixture:
                if not await asyncio.to_thread(voiceover._update, row["id"], {
                    "submission_started_at": voiceover.utc_now_iso(),
                }, reserve=True):
                    raise RuntimeError("Staging submission reserved twice")
                _created_task_id(httpx.Response(200, json={"code": 402}, request=httpx.Request("POST", "https://kie-fixture.invalid")))
                raise AssertionError("The rejected fixture unexpectedly received a provider ID")
            if row["text"] == "NABEX VOICEOVER LOST-REPLY-V2" and not row.get("task_id"):
                job_id = row["id"]
                key = "nabex:stage:voiceover:lost-reply-v2:" + job_id
                task_id = "voiceover-stub-" + job_id
                if await asyncio.to_thread(voiceover._update, job_id, {
                    "submission_started_at": voiceover.utc_now_iso(),
                }, reserve=True):
                    # Record acceptance only in the stub, then stop before NABEX receives the response.
                    await redis.set(key, instance, ex=86400)
                    print(f"VOICEOVER_LOST_REPLY_WAITING_RESTART job={job_id}", flush=True)
                    await asyncio.Future()
                if await redis.get(key) == instance:
                    await asyncio.Future()
                if not await redis.exists(key):
                    raise RuntimeError("The staging provider has no recorded acceptance")
                async with httpx.AsyncClient(timeout=15) as client:
                    for _ in range(2):
                        result = await client.post(voiceover.callback_url(job_id), json={"data": {"taskId": task_id}})
                        if result.status_code != 200:
                            raise RuntimeError(f"Staging voiceover callback returned {result.status_code}")
                print(f"VOICEOVER_LOST_REPLY_CALLBACK_RECORDED job={job_id}", flush=True)
            audio = await synthesize(row, **kwargs)
            if row["text"] == "NABEX VOICEOVER FAIL":
                raise voiceover.ElevenTTSTaskFailed("Staging provider rejection")
            if row["text"] == "NABEX VOICEOVER RESTART":
                key = "nabex:stage:voiceover:first-instance:" + row["id"]
                await redis.set(key, instance, nx=True, ex=3600)
                if await redis.get(key) == instance:
                    print(f"VOICEOVER_STAGE_WAITING_RESTART job={row['id']}", flush=True)
                    await asyncio.Future()
            return audio

        async def process_voiceover(job, queue_name):
            await voiceover.process(job, queue_name)
            row = await asyncio.to_thread(voiceover.get_job, job["job_id"])
            if row and row["user_id"] == voiceover_fixture_user and row["text"] in {rejected_fixture, resumed_fixture}:
                rejected = row["text"] == rejected_fixture
                events = await asyncio.to_thread(lambda: voiceover.supabase.table("bot_balance_ledger")
                    .select("delta_tokens,reason").eq("ref_id", row["id"]).execute().data)
                charges = [x["delta_tokens"] for x in events if x["reason"] == "video_voiceover"]
                refunds = [x["delta_tokens"] for x in events if x["reason"] == "video_voiceover_refund"]
                assert charges == [-row["cost_tokens"]]
                assert refunds == ([row["cost_tokens"]] if rejected else [])
                if rejected:
                    assert row["status"] == "failed" and not row.get("task_id") and not row.get("output_path")
                else:
                    assert row["status"] == "completed"
                    result = await asyncio.to_thread(voiceover._download_storage_bytes, row["output_path"])
                    assert result[4:8] == b"ftyp"
                print(f"VOICEOVER_V3_VERIFIED job={row['id']} status={row['status']} charges={len(charges)} refunds={len(refunds)}", flush=True)
                return
            if not row or row["text"] != "NABEX VOICEOVER LOST-REPLY-V2" or row["status"] != "completed":
                return
            events = await asyncio.to_thread(lambda: voiceover.supabase.table("bot_balance_ledger")
                .select("delta_tokens,reason").eq("ref_id", row["id"]).execute().data)
            expected = [{"delta_tokens": -row["cost_tokens"], "reason": "video_voiceover"}]
            result = await asyncio.to_thread(voiceover._download_storage_bytes, row["output_path"])
            if events != expected or result[4:8] != b"ftyp":
                raise RuntimeError("The staging voiceover MP4 or balance journal is inconsistent")
            print(f"VOICEOVER_LOST_REPLY_VERIFIED job={row['id']} mp4=1 charges=1 refunds=0 tokens={row['cost_tokens']}", flush=True)

        voiceover._synthesize = stage_synthesis
        await consume(voiceover.QUEUE, process_voiceover)

    async def enqueue_voiceover_fixtures():
        from app.services.video_editor_service import create_workspace_upload_record

        os.environ["NABEX_VIDEO_VOICEOVER_TOKENS_PER_1000_CHARS"] = "1"
        uid = voiceover_fixture_user
        cases = [(label, str(uuid5(NAMESPACE_URL, "nabex:stage:voiceover:" + label)))
                 for label in ("REJECT-CREATE-V3", "RESUME-LOGIN-V3")]
        try:
            pending = [(label, job_id) for label, job_id in cases
                       if not await asyncio.to_thread(voiceover.get_job, job_id, uid)]
            if not pending:
                return
            await asyncio.to_thread(lambda: voiceover.supabase.table("bot_user_balance").upsert(
                {"telegram_user_id": uid, "balance_tokens": 10},
                on_conflict="telegram_user_id", ignore_duplicates=True,
            ).execute())
            fixture = Path(__file__).parent / "tests" / "fixtures" / "robot-stage25-480.mp4"
            source = await asyncio.to_thread(
                create_workspace_upload_record, user_id=uid, filename="robot.mp4", content_type="video/mp4",
                raw_bytes=fixture.read_bytes(),
            )
            for label, job_id in pending:
                fields = {
                    "source_type": "upload", "source_id": source["id"],
                    "text": "NABEX VOICEOVER " + label, "voice_id": "EXAVITQu4vr4xnSDxMaL", "original_volume": 0,
                }
                if label == "RESUME-LOGIN-V3":
                    # Simulate API persistence before the original session managed to enqueue the job.
                    await asyncio.to_thread(lambda: voiceover.supabase.table(voiceover.TABLE).upsert(
                        {"id": job_id, "user_id": uid, "billing_user_id": uid, "cost_tokens": 1, **fields},
                        on_conflict="id", ignore_duplicates=True,
                    ).execute())
                    assert await voiceover.resume(job_id, uid + 1) is None
                    assert (await voiceover.resume(job_id, uid))["id"] == job_id
                    assert (await voiceover.resume(job_id, uid))["id"] == job_id
                else:
                    await voiceover.launch(uid, job_id, fields, 1)
                print(f"VOICEOVER_STAGE_FIXTURE {label} job={job_id}", flush=True)
        except Exception as exc:
            print(f"VOICEOVER_STAGE_FIXTURE_ERROR {type(exc).__name__}: {exc}", flush=True)
    from happywan_restart_stage import run as restart_probe
    from kling3_new_restart_stage import run as kling_restart_probe
    from kling3_new_queue_stage import consume as consume_kling3
    async def verify_restart():
        try:
            await restart_probe()
        except Exception as exc:
            print(f"HAPPYWAN_RESTART_ERROR {type(exc).__name__}: {exc}", flush=True)
    async def verify_kling_restart():
        try:
            await kling_restart_probe()
        except Exception as exc:
            print(f"KLING3_NEW_STAGE_RECOVERY_ERROR {type(exc).__name__}: {exc}", flush=True)
    import seedance_standard_toapis as adapter
    from fast480_stage_transport import install
    from worker_gen import GenQueueControl, WorkerActivity, consume_toapis_queues, MAX_CONCURRENCY, _handle_dubbing_job
    from video_dubbing import QUEUE_NAME as dubbing_queue

    install()
    # Exercise the isolated SiteImage consumers in a separate interpreter so
    # their fake queues and delivery handlers cannot affect this worker.
    probe = await asyncio.create_subprocess_exec(sys.executable, "-m", "siteimage_pause_stage_test")
    if await probe.wait() != 0:
        print("[siteimage-drain] acceptance failed", flush=True)
    from queue_redis import _queue_key, get_redis
    redis = await get_redis()
    for model in (adapter.FAST_MODEL, adapter.STANDARD_1080_MODEL):
        variant = adapter.PROFILES[model].variant
        await redis.set(_queue_key(f"control:seedance-{variant}-backend"), "toapis", nx=True)
    from worker_redactor import _seedance25_worker_slot
    from nano_pro_stage import consume
    from happywan_toapis_stage import consume as consume_happywan, consume_confirmed as consume_happywan_confirmation
    from nano_pro_ui_stage import consume_ui
    from worker_workspace_image import siteimage_pause
    from staging_kie_delivery import consume as consume_kie_delivery
    for model in ("seedance25-480p", "seedance25-720p"):
        await adapter._routing_backend("toapis", model=model)
    await asyncio.gather(
        consume_voiceover(),
        enqueue_voiceover_fixtures(),
        verify_restart(),
        verify_kling_restart(),
        consume_kling3(redis),
        consume_happywan(),
        consume_happywan_confirmation(),
        siteimage_pause.serve(),
        consume_kie_delivery(),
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
    os.environ["NABEX_MAGI2_WORKSPACE_ENABLED"] = "1"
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
    from nano_pro_stage import routes
    routes(app)
    from fastapi.staticfiles import StaticFiles
    from nano_pro_ui_stage import bind_api, TEST_PROMPT, FAIL_PROMPT
    bind_api(app)
    app.mount("/staging/image-studio", StaticFiles(directory=Path(__file__).parent / "web_workspace_frontend", html=True))
    from kling45_render_staging import _store
    from toapis_video_staging_ui import magi2_video_studio_router
    app.include_router(magi2_video_studio_router(_store(), magi2_trial_key))
    selected_until = 0.0
    prompt_until = 0.0
    stage_origin = "https://nabex-backend-stage.onrender.com"
    consent_path = "/staging/seedance-consent"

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
        response = JSONResponse({"ok": True}, headers={"Cache-Control": "private, no-store"})
        _set_workspace_session_cookie(response, create_access_token(user={**account, "linked_telegram_user_id": user["id"]}, ttl_seconds=900))
        return response

    @app.get("/staging/fixtures/robot-stage25-{resolution}.mp4")
    def robot_fixture(resolution: str):
        if resolution not in {"480p", "720p"}:
            raise HTTPException(404)
        return FileResponse(Path(__file__).parent / "tests" / "fixtures" / f"robot-stage25-{resolution[:-1]}.mp4", media_type="video/mp4")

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
<label>Модель <select id="model"><option value="">Выберите модель</option><option value="kling-3.0-new">Kling 3.0 New · 5 секунд</option><option value="seedance-kie-480p">Seedance 2.0 Fast · 480p · 4 секунды</option><option value="seedance-kie-1080p">Seedance 2.0 Standard · 1080p · 4 s</option><option value="seedance25-480p">Seedance 2.5 · 480p · 4 s</option><option value="seedance25-720p">Seedance 2.5 · 720p · 4 s</option></select></label><button type="button" data-test="failure">Проверить возврат</button>
<button type="button" data-test="video">Создать видео с роботом</button>
<p id="generation" aria-live="polite"></p><video controls playsinline hidden style="width:100%"></video></section></main>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<script>
const statusBox = document.querySelector('[role=status]');
const submit = document.querySelector('button');
(async () => {
  const app = window.Telegram?.WebApp;
  if (!app?.initData) {
    const session = await fetch('/api/workspace/legal/status', {cache:'no-store'});
    if (session.ok && (await session.json()).legal_status?.complete) {
      document.querySelector('form').hidden = true;
      document.querySelector('#tests').hidden = false;
      statusBox.textContent = 'Тестовая сессия Video Studio';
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
      document.querySelector('#tests').hidden = false;
      statusBox.textContent = 'Вход выполнен. Согласия подтверждены.';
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
    status.textContent = 'Согласия сохранены в тестовой базе NABEX.';
    document.querySelector('#tests').hidden = false;
  } catch (error) { status.textContent = error.message; button.disabled = false; }
});
document.querySelector('#tests').addEventListener('click', async event => {
  const intent = event.target.dataset.test;
  if (!intent || !document.querySelector('#model').value) return;
  const controls = [...document.querySelectorAll('#tests button')];
  controls.forEach(button => button.disabled = true);
  const status = document.querySelector('#generation');
  status.textContent = 'Отправляем задачу…';
  try {
    const model = document.querySelector('#model').value;
    const is25 = model.startsWith('seedance25-');
    const kling = model === 'kling-3.0-new';
    if (kling && intent !== 'video') throw Error('Для Kling доступна проверка восстановления.');
    const hd = document.querySelector('#model').value === 'seedance-kie-1080p';
    const fields = new URLSearchParams({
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
            allowed = (
                str(user.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                and chat.get("type") == "private"
                and str(chat.get("id")) == str(user.get("id"))
                and (not str(callback.get("data") or "").startswith("nbpn:") or _ensure_state(int(user["id"]), int(user["id"])).get("mode") == "nano_banana_pro_new")
                and (callback.get("data") == "seedance_prompt:done" or str(callback.get("data") or "").startswith(("seedance25_confirm:run:", "nbpn:res:", "nbpn:aspect:")))
                and (str(callback.get("data") or "").startswith("nbpn:") or monotonic() < prompt_until)
            )
            if allowed and callback.get("data") != "seedance_prompt:done":
                prompt_until = 0.0
                selected_until = 0.0
            return allowed
        message = update.get("message") or {}
        user = message.get("from") or {}
        chat = message.get("chat") or {}
        if str(user.get("id")) != os.environ["KLING45_PILOT_TELEGRAM_ID"] or chat.get("type") != "private":
            return False
        text = str(message.get("text") or "").strip().casefold()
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
                message = update.get("message") or {}
                sender = message.get("from") or {}
                chat = message.get("chat") or {}
                command = str(message.get("text") or "").strip().casefold()
                pilot = (
                    chat.get("type") == "private"
                    and str(chat.get("id")) == str(sender.get("id")) == os.environ["KLING45_PILOT_TELEGRAM_ID"]
                )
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
                if (
                    command == "/seedance_consent" and pilot
                ):
                    return JSONResponse({
                        "method": "sendMessage", "chat_id": chat["id"],
                        "text": "Откройте форму согласий для теста NABEX.",
                        "reply_markup": {"inline_keyboard": [[{
                            "text": "Открыть форму согласий",
                            "web_app": {"url": stage_origin + consent_path},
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
            if (form.get("provider"), form.get("model")) == ("kling", "kling-3.0-new"):
                fields = {"provider", "model", "mode", "prompt", "duration", "resolution",
                          "aspect_ratio", "max_tokens", "client_request_id"}
                if (set(form) <= fields and form.get("mode") == "text_to_video"
                        and str(form.get("duration")) == "5" and form.get("resolution") == "std"
                        and prompt == "nabex kling restart robot"):
                    return await call_next(request)
                return JSONResponse({"detail": "Kling staging fixture required"}, status_code=400)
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

