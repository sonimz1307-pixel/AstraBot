import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
import httpx
from pydantic import BaseModel, Field

import seed_audio_toapis as provider
import video_dubbing as jobs
from app.services.workspace_auth import get_current_workspace_user

router = APIRouter(prefix="/api/workspace/video/dubbing", tags=["video-dubbing"])


class LaunchDubbing(BaseModel):
    quote_id: UUID
    cost_tokens: int = Field(ge=1, le=72)


def _require_enabled():
    if not jobs.enabled():
        raise HTTPException(503, "Перевод видео пока недоступен.")


@router.get("/options")
async def options():
    return {
        "enabled": jobs.enabled(),
        "languages": provider.TARGET_LANGUAGES,
        "seconds_per_token": provider.SECONDS_PER_TOKEN,
    }


@router.post("/quote")
async def quote(file: UploadFile = File(...), target_language: str = Form(...), user=Depends(get_current_workspace_user)):
    _require_enabled()
    try:
        raw = await file.read(provider.MAX_INPUT_BYTES + 1)
        row = await asyncio.to_thread(
            jobs.prepare, int(user["telegram_user_id"]), raw, file.filename or "", file.content_type or "", target_language,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return jobs.public_status(row)


@router.post("/run")
async def run(request: LaunchDubbing, user=Depends(get_current_workspace_user)):
    _require_enabled()
    try:
        row = await jobs.launch(int(user["telegram_user_id"]), request.quote_id, request.cost_tokens)
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    except jobs.queue.ToAPIsPending:
        raise HTTPException(503, "Статус запуска уточняется. Можно повторить подтверждение.") from None
    return jobs.public_status(row)


@router.get("/history")
async def history(response: Response, offset: int = Query(0, ge=0), user=Depends(get_current_workspace_user)):
    _require_enabled()
    response.headers["Cache-Control"] = "private, no-store"
    return await asyncio.to_thread(jobs.completed_history, int(user["telegram_user_id"]), offset, 20)


@router.get("/{job_id}")
async def status(job_id: UUID, user=Depends(get_current_workspace_user)):
    row = await asyncio.to_thread(jobs.get_job, job_id, int(user["telegram_user_id"]))
    if not row:
        raise HTTPException(404, "Заявка на перевод не найдена.")
    return jobs.public_status(row)


@router.get("/{job_id}/subtitles")
async def subtitles(job_id: UUID, user=Depends(get_current_workspace_user)):
    row = await asyncio.to_thread(jobs.get_job, job_id, int(user["telegram_user_id"]))
    if not row or row["status"] != "completed":
        raise HTTPException(404, "Субтитры ещё недоступны.")
    try:
        data = await provider.read_subtitles(row["subtitles_url"])
    except (ValueError, httpx.HTTPError):
        raise HTTPException(502, "Не удалось скачать субтитры. Попробуйте ещё раз.") from None
    return Response(data, media_type="application/x-subrip", headers={
        "Content-Disposition": 'attachment; filename="subtitles.srt"', "Cache-Control": "private, no-store",
    })
