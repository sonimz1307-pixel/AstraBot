"""Protected one-shot Video Studio acceptance route for Render staging."""

import os
from urllib.error import HTTPError
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from toapis_staging import STAGING_SERVICE, magi2_robot_gift_payload, request_task, robot_payload
from workshop_staging_editor import SITE_ORIGIN, require_review


PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Video Studio · NABEX Staging</title>
<style>body{margin:3rem auto;padding:0 1rem;max-width:48rem;background:#181719;color:#faf7f3;font:1rem system-ui}button{padding:.7rem 1rem;border-radius:.5rem}video{width:100%;margin-top:1rem}a{color:#ffd09a}</style>
<main><h1>Video Studio</h1><p>ToAPIs · Seedance 2.0 Fast · робот NABEX · 720p · 4 секунды</p>
<button id="start" disabled>Создать тестовое видео</button><p id="status" role="status">Проверяем задачу…</p>
<video id="video" controls hidden></video><p><a id="file" hidden>Открыть MP4</a></p></main>
<script>
const start=document.querySelector('#start'), statusBox=document.querySelector('#status');
const video=document.querySelector('#video'), file=document.querySelector('#file');
async function refresh(method='GET') {
  start.disabled=true;
  try {
    const response=await fetch(location.pathname+'/task',{method,cache:'no-store'});
    const data=await response.json();
    if(!response.ok) throw Error(data.detail || 'Ошибка запроса');
    if(data.status==='ready'){statusBox.textContent='Готово к тесту';start.disabled=false;return;}
    statusBox.textContent=[data.status,data.id,data.provider_http_status && 'HTTP '+data.provider_http_status,data.billing?.credits && data.billing.credits+' кредита'].filter(Boolean).join(' · ');
    if(data.video){video.src=file.href=data.video;video.hidden=file.hidden=false;return;}
    if(['queued','pending','in_progress','processing','running','Ожидаем подтверждения задачи'].includes(data.status)) setTimeout(refresh,5000);
  } catch(error) {statusBox.textContent=error.message;}
}
start.addEventListener('click',()=>refresh('POST'));refresh();
</script></html>"""


def video_studio_router(store):
    router = APIRouter(dependencies=[Depends(require_review)])

    _register_test(
        router, store, "/staging/video-studio",
        "nabex-video-studio-robot-fast-720p-v1", robot_payload,
    )
    return router


def magi2_video_studio_router(store, trial_key):
    router = APIRouter(dependencies=[Depends(require_review)])
    _register_test(
        router, store, "/staging/video-studio/magi-2",
        "nabex-magi2-robot-gift-vertical-v1", magi2_robot_gift_payload,
        "ToAPIs · MAGI-2 · подарок роботу-малышу · 1080p · 9:16 · 5 секунд",
        trial_key=trial_key,
    )
    return router


def _register_test(router, store, path, business_id, build_payload, title=None, *, trial_key=None):
    key_name = f"nabex:toapis:staging:{business_id}"

    def config():
        key = (os.environ.get("TOAPIS_TRIAL_KEY", "") if trial_key is None else trial_key).strip()
        robot = os.environ.get("TOAPIS_ROBOT_URL", "").strip()
        if os.environ.get("RENDER_SERVICE_ID") != STAGING_SERVICE or not key or not robot:
            raise HTTPException(503, "Тестовый провайдер не настроен.")
        return key, robot

    @router.get(path, response_class=HTMLResponse)
    def page():
        config()
        html = PAGE.replace(
            "ToAPIs · Seedance 2.0 Fast · робот NABEX · 720p · 4 секунды", title,
        ) if title else PAGE
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @router.get(path + "/task")
    def status():
        from anyio import from_thread
        from staging_video_moderation import VideoOutputRejected, enabled, review_url

        key, _ = config()
        state = store.get(key_name)
        if not state:
            return {"status": "ready"}
        if state == "reserved":
            try:
                result = request_task(key, task_id=business_id)
            except OSError:
                return {"status": "Ожидаем подтверждения задачи", "id": business_id}
            task_id = result.get("id")
            if result.get("client_business_id") != business_id or not _valid_task_id(task_id):
                return {"status": "Ожидаем подтверждения задачи", "id": business_id}
            store.set(key_name, task_id)
            state = task_id
        if state.startswith("rejected:"):
            return {"status": "Отклонено ToAPIs", "provider_http_status": state.split(":")[1]}
        try:
            result = request_task(key, task_id=state)
        except OSError as exc:
            raise HTTPException(502, "Не удалось получить статус ToAPIs.") from exc
        media = (result.get("result") or {}).get("data") or [{}]
        video = media[0].get("fallback_url") or media[0].get("url")
        if video and (
            urlsplit(video).scheme != "https"
            or urlsplit(video).hostname not in {"files.toapis.xyz", "files.toapis.com"}
        ):
            video = None
        if video and enabled():
            try:
                from_thread.run(review_url, video)
            except VideoOutputRejected as exc:
                return {"id": state, "status": "failed", "error": str(exc), "video": None}
        return {"id": state, "status": result.get("status"), "billing": result.get("billing"), "video": video}

    @router.post(path + "/task")
    def submit(request: Request):
        if request.headers.get("origin") != SITE_ORIGIN:
            raise HTTPException(403, "Недопустимый источник запроса.")
        key, robot = config()
        payload = build_payload(robot, business_id)
        if not store.set(key_name, "reserved", nx=True):
            return status()
        try:
            result = request_task(key, payload=payload)
        except HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code not in {408, 409}:
                store.set(key_name, f"rejected:{exc.code}")
                raise HTTPException(502, f"ToAPIs отклонил запрос (HTTP {exc.code}).") from exc
            raise HTTPException(502, "Запрос мог быть принят. Повторный запуск заблокирован.") from exc
        except OSError as exc:
            raise HTTPException(502, "Запрос мог быть принят. Повторный запуск заблокирован.") from exc
        task_id = result.get("id")
        if not _valid_task_id(task_id):
            raise HTTPException(502, "ToAPIs не вернул корректный идентификатор задачи.")
        store.set(key_name, task_id)
        return {"id": task_id, "status": result.get("status") or "queued"}

def _valid_task_id(task_id):
    return isinstance(task_id, str) and task_id.startswith("tsk_vid_") and task_id[8:].isalnum()
