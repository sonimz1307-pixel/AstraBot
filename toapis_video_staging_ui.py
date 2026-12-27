"""Protected one-shot Video Studio acceptance route for Render staging."""

import os
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from toapis_staging import STAGING_SERVICE, request_task, robot_payload
from workshop_staging_editor import SITE_ORIGIN, require_review


BUSINESS_ID = "nabex-video-studio-robot-fast-720p-v1"
KEY = f"nabex:toapis:staging:{BUSINESS_ID}"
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
    statusBox.textContent=[data.status,data.id,data.billing?.credits && data.billing.credits+' кредита'].filter(Boolean).join(' · ');
    if(data.video){video.src=file.href=data.video;video.hidden=file.hidden=false;return;}
    if(['queued','pending','in_progress','processing','running'].includes(data.status)) setTimeout(refresh,5000);
  } catch(error) {statusBox.textContent=error.message;}
}
start.addEventListener('click',()=>refresh('POST'));refresh();
</script></html>"""


def video_studio_router(store):
    router = APIRouter(dependencies=[Depends(require_review)])

    def config():
        key = os.environ.get("TOAPIS_TRIAL_KEY", "").strip()
        robot = os.environ.get("TOAPIS_ROBOT_URL", "").strip()
        if os.environ.get("RENDER_SERVICE_ID") != STAGING_SERVICE or not key or not robot:
            raise HTTPException(503, "Тестовый провайдер не настроен.")
        return key, robot

    @router.get("/staging/video-studio", response_class=HTMLResponse)
    def page():
        config()
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-store"})

    @router.get("/staging/video-studio/task")
    def status():
        key, _ = config()
        state = store.get(KEY)
        if not state:
            return {"status": "ready"}
        if state == "reserved":
            return {"status": "Проверьте задачу у провайдера по идентификатору запроса", "id": BUSINESS_ID}
        try:
            result = request_task(key, task_id=state)
        except OSError as exc:
            raise HTTPException(502, "Не удалось получить статус ToAPIs.") from exc
        media = (result.get("result") or {}).get("data") or [{}]
        video = media[0].get("fallback_url")
        if video and (urlsplit(video).scheme != "https" or urlsplit(video).hostname != "files.toapis.xyz"):
            video = None
        return {"id": state, "status": result.get("status"), "billing": result.get("billing"), "video": video}

    @router.post("/staging/video-studio/task")
    def submit(request: Request):
        if request.headers.get("origin") != SITE_ORIGIN:
            raise HTTPException(403, "Недопустимый источник запроса.")
        key, robot = config()
        payload = robot_payload(robot, BUSINESS_ID)
        if not store.set(KEY, "reserved", nx=True):
            return status()
        try:
            result = request_task(key, payload=payload)
        except OSError as exc:
            raise HTTPException(502, "Запрос мог быть принят. Повторный запуск заблокирован.") from exc
        task_id = result.get("id")
        if not isinstance(task_id, str) or not task_id.startswith("tsk_vid_") or not task_id[8:].isalnum():
            raise HTTPException(502, "ToAPIs не вернул корректный идентификатор задачи.")
        store.set(KEY, task_id)
        return {"id": task_id, "status": result.get("status") or "queued"}

    return router
