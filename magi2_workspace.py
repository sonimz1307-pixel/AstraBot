"""Video Studio entry point and reliable worker for MAGI-2."""

import asyncio
import hashlib
import json
import os
import shutil
from time import monotonic
from pathlib import Path
from video_moderation import VideoModerationDenied
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import HTTPException
from magi2_video_duration import InvalidMagi2Video, fit_duration

import magi2_toapis as magi2
import muse_video2_toapis as muse
import seedance_standard_toapis as transport


EXPORT_QUEUE = "magi2-4k-export-v1"


def enabled() -> bool:
    return os.getenv("NABEX_MAGI2_WORKSPACE_ENABLED", "").strip() == "1"


def export_queue_enabled() -> bool:
    return os.getenv("NABEX_MAGI2_4K_EXPORT_QUEUE", "").strip() == "1"


def magi25_enabled() -> bool:
    return os.getenv("NABEX_MAGI25_ENABLED", "").strip() == "1"


async def submit(form, uid, *, telegram_chat_id=None):
    from app.routers import web_workspace_api as ww

    if telegram_chat_id is not None and (telegram_chat_id != uid or uid <= 0):
        raise HTTPException(403, "MAGI-2 доступен в личном чате.")
    model = form.get("model")
    is_25 = model == magi2.MODEL_25
    is_muse = model == muse.MODEL
    label = muse.LABEL if is_muse else "MAGI-2"
    available = muse.enabled() if is_muse else magi25_enabled() if is_25 else telegram_chat_id is not None or enabled()
    if not available or ww.supabase is None:
        raise HTTPException(503, f"{label} пока недоступен.")
    request_id = ww._normalize_workspace_video_client_request_id(form.get("client_request_id"))
    if not request_id:
        raise HTTPException(422, "Для MAGI-2 требуется идентификатор запроса.")
    try:
        if model not in (magi2.MODEL, magi2.MODEL_25, muse.MODEL):
            raise ValueError("Unsupported MAGI-2 model")
        request = {
            "prompt": str(form.get("prompt") or "").strip(),
            "mode": str(form.get("mode") or ""),
            "duration": int(str(form.get("duration") or "5")),
            "aspect_ratio": str(form.get("aspect_ratio") or "9:16"),
            "resolution": str(form.get("resolution") or (muse.RESOLUTION if is_muse else "1080p")),
            "generate_audio": is_muse or ww._parse_form_bool(form.get("enable_audio")),
        }
        if is_muse:
            muse.validate_options(request["prompt"], request["mode"], request["duration"],
                                  request["aspect_ratio"], request["resolution"])
            if form.get("last_frame") or any(form.getlist("reference_" + kind) for kind in ("images", "videos", "audios")):
                raise ValueError("Muse Video 2: поддерживается один стартовый кадр.")
            tokens = muse.token_price(request["duration"])
        else:
            magi2.validate_options(request["prompt"], request["mode"], request["duration"],
                                   request["aspect_ratio"], model=model)
            magi2.validate_export_resolution(request["resolution"])
            tokens = magi2.token_price(request["duration"], model=model)
        if is_25 and telegram_chat_id is None and request["mode"] == "omni_reference":
            videos = form.getlist("reference_videos")
            if len(videos) > 10:
                raise ValueError("MAGI 2.5: максимум 10 видеореференсов.")
            reference_ms = 0
            for video in videos:
                reference_ms += await _reference_duration_ms(video)
            request["reference_ms"] = reference_ms
            tokens = magi2.magi25_price(request["duration"], reference_ms)
        confirmed = int(str(form.get("max_tokens") or "0"))
        if confirmed < tokens or (is_muse and confirmed != tokens):
            raise ValueError(f"Стоимость — {tokens} ток. Обновите цену перед запуском.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    family = "muse-video-2" if is_muse else "magi25" if is_25 else "magi2"
    generation_id = str(uuid5(NAMESPACE_URL, f"nabex:workspace:{family}:{uid}:{request_id}"))
    existing = ww.get_workspace_generation_row(uid, generation_id)
    if existing:
        from queue_redis import reliable_job_was_enqueued
        if existing["status"] != "queued" or await reliable_job_was_enqueued(
            queue_name=transport.WEB_QUEUE, job_id=generation_id,
        ) is not False:
            return ww._workspace_video_idempotent_replay(uid, existing, provider_label=label)
        stored_request = (existing["prompt"], existing["mode"], int(existing["duration_sec"]),
                          existing["aspect_ratio"], existing["resolution"], bool(existing["enable_audio"]))
        retry_request = (request["prompt"], request["mode"], request["duration"],
                         request["aspect_ratio"], request["resolution"], request["generate_audio"])
        if stored_request != retry_request:
            raise HTTPException(409, "Этот идентификатор уже связан с другой заявкой MAGI-2.")

    mode = request["mode"]
    if mode == "image_to_video":
        request["first_frame_url"] = await _upload_image(ww, uid, form.get("start_frame"), "magi2_first_frame")
        if form.get("last_frame"):
            request["last_frame_url"] = await _upload_image(ww, uid, form.get("last_frame"), "magi2_last_frame")
    elif mode == "omni_reference":
        limits = (50, 10, 10) if is_25 else (10, 5, 5)
        for medium, limit in zip(("image", "video", "audio"), limits):
            files = form.getlist(f"reference_{medium}s")
            if len(files) > limit:
                raise HTTPException(422, f"MAGI-2: не более {limit} {medium} референсов.")
            if medium == "image":
                request["reference_image_urls"] = [
                    await _upload_image(ww, uid, file, f"magi2_ref_{index}")
                    for index, file in enumerate(files)
                ]
            else:
                request[f"reference_{medium}_urls"] = [
                    await _upload_media(ww, uid, file, medium) for file in files
                ]
    try:
        if is_muse:
            muse.build_payload(request, f"nabex-{family}-{generation_id}")
        else:
            magi2.build_payload(request, f"nabex-{family}-{generation_id}", model=model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    row = {
        "id": generation_id, "user_id": str(uid), "provider": "magi2", "model": model,
        "mode": mode, "prompt": request["prompt"], "status": "queued",
        "origin": "telegram" if telegram_chat_id else "workspace",
        "aspect_ratio": request["aspect_ratio"], "resolution": request["resolution"],
        "duration_sec": request["duration"], "enable_audio": request["generate_audio"],
    }
    if request.get("reference_ms"):
        row["magi25_reference_quote_tokens"] = tokens
    if existing and existing.get("magi25_reference_quote_tokens") != row.get("magi25_reference_quote_tokens"):
        raise HTTPException(409, "Стоимость заявки с этим идентификатором уже зафиксирована.")
    if not existing:
        try:
            ww._insert_workspace_generation(row)
        except Exception:
            existing = ww.get_workspace_generation_row(uid, generation_id)
            if existing:
                return ww._workspace_video_idempotent_replay(uid, existing, provider_label=label)
            raise

    # The worker debits only after a job has been durably admitted to the queue.
    job = {
        "kind": "workspace_magi2_video_run", "job_id": generation_id,
        "generation_id": generation_id, "user_id": uid, "request": request,
        "cost_tokens": tokens,
    }
    if telegram_chat_id is not None:
        job["telegram_chat_id"] = telegram_chat_id
    if is_25 or is_muse:
        job["model"] = model
    try:
        await transport.enqueue(job, transport.WEB_QUEUE)
    except transport.ToAPIsPending as exc:
        raise HTTPException(503, "Статус заявки MAGI-2 уточняется.") from exc
    except Exception as exc:
        ww._mark_workspace_generation_failed(generation_id, "Не удалось поставить MAGI-2 в очередь.", error_code="enqueue_failed")
        raise HTTPException(503, "Не удалось поставить MAGI-2 в очередь.") from exc
    return {"ok": True, "generation_id": generation_id, "task_id": generation_id,
            "status": "queued", "cost_tokens": tokens}


async def _upload_image(ww, uid, file, slot):
    if not getattr(file, "filename", None):
        raise HTTPException(422, "Выберите изображение для MAGI-2.")
    raw = await file.read(10 * 1024 * 1024 + 1)
    if not 0 < len(raw) <= 10 * 1024 * 1024:
        raise HTTPException(422, "Размер изображения MAGI-2 должен быть до 10 МБ.")
    return ww._upload_workspace_input_image(uid, raw, filename=file.filename, slot=slot)


async def _reference_duration_ms(file):
    import math
    from app.services.trend_assets import validate_media, TrendAssetError

    if not getattr(file, "filename", None):
        raise ValueError("Выберите файл видеореференса.")
    limit = 50 * 1024 * 1024
    raw = await file.read(limit + 1)
    await file.seek(0)
    if len(raw) > limit:
        raise ValueError("Размер видеореференса превышает 50 МБ.")
    try:
        _, _, _, metadata = await asyncio.to_thread(validate_media, raw, "video")
        seconds = metadata["duration_seconds"]
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Некорректная длительность видеореференса.")
        return math.ceil(seconds * 1000)
    except TrendAssetError as exc:
        raise ValueError("Не удалось определить длительность видеореференса.") from exc


async def _upload_media(ww, uid, file, medium):
    from app.services.workspace_worker_jobs import _workspace_upload_url

    if not getattr(file, "filename", None):
        raise HTTPException(422, "Выберите медиафайл для MAGI-2.")
    content_type = str(file.content_type or "")
    allowed = {"video": {"video/mp4", "video/quicktime"}, "audio": {"audio/mpeg", "audio/wav", "audio/x-wav"}}
    limit = (50 if medium == "video" else 15) * 1024 * 1024
    if content_type not in allowed[medium]:
        raise HTTPException(422, "Неподдерживаемый формат медиа для MAGI-2.")
    raw = await file.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise HTTPException(422, "Размер медиафайла превышает лимит MAGI-2.")
    row = ww.create_workspace_upload_record(
        user_id=uid, filename=file.filename, raw_bytes=raw, content_type=content_type,
    )
    return _workspace_upload_url(uid, str(row["id"]))


def _settle(ww, uid, generation_id, tokens, fingerprint, action):
    from billing_db import resolve_billing_user_id
    response = ww.supabase.rpc("nabex_magi2_workspace_settle", {
        "p_user_id": int(resolve_billing_user_id(uid)), "p_ref_id": generation_id,
        "p_amount": tokens, "p_fingerprint": fingerprint, "p_action": action,
        "p_ledger_id": str(uuid4()),
    }).execute()
    return response.data


async def _archive_exact_video(ww, uid, generation_id, url, duration, resolution, *, require_audio=False):
    from video_moderation import review_output_file

    source, _, _ = await ww._download_video_to_tempfile(url)
    try:
        with TemporaryDirectory(prefix="nabex-magi2-") as directory:
            output = Path(directory) / "result.mp4"
            started = monotonic()
            if resolution == "4K":
                print(f"MAGI-2 4K encode started generation={generation_id}", flush=True)
            options = {"resolution": resolution}
            if require_audio:
                options.update(require_audio=True, upscale_1080p=True)
            path = await fit_duration(Path(source), output, duration, **options)
            await review_output_file(str(path))
            if resolution == "4K":
                print(f"MAGI-2 4K encode finished generation={generation_id} seconds={monotonic() - started:.3f}", flush=True)
            uploaded = await asyncio.to_thread(
                ww._upload_workspace_video_file,
                local_path=str(path), user_id=uid, generation_id=generation_id,
                content_type="video/mp4",
            )
        if not uploaded.get("storage_path"):
            raise RuntimeError("MAGI-2 archive did not return a storage path")
        # Only the verified file is eligible for playback or download.
        ww._update_workspace_generation(generation_id, {
            "status": "completed", "storage_path": uploaded["storage_path"],
            "provider_video_url": None, "file_size_bytes": uploaded["file_size_bytes"],
            "mime_type": "video/mp4", "completed_at": ww._utc_now_iso(),
            "error_code": None, "error_message": None,
        })
    finally:
        Path(source).unlink(missing_ok=True)


async def _refund(ww, uid, generation_id, tokens, fingerprint, error):
    import video_moderation as moderation

    detail = moderation.failure_reason(error)
    if detail:
        ww._update_workspace_generation(generation_id, {
            "status": "processing", "error_code": "moderation_refund_pending",
            "error_message": detail,
        })
    refund = await asyncio.to_thread(_settle, ww, uid, generation_id, tokens, fingerprint, "refund")
    if refund not in {"refunded", "already_refunded"}:
        raise RuntimeError("MAGI-2 refund was not confirmed")
    message = "Не удалось подготовить видео выбранной длительности или разрешения."
    error_code = "video_duration_error"
    if isinstance(error, transport.ToAPIsFailed):
        message = "ToAPIs отклонил задачу."
        error_code = "provider_error"
    if detail:
        message = moderation.with_confirmed_refund(detail, tokens)
        error_code = "content_policy_rejected"
    else:
        message = f"{message} Возврат на баланс: {tokens} ток."
    ww._mark_workspace_generation_failed(generation_id, message, error_code=error_code)


async def process(job):
    """Return True when the export queue owns completion and delivery."""
    from app.routers import web_workspace_api as ww

    uid = int(job["user_id"])
    generation_id = job["generation_id"]
    request = job["request"]
    row = ww.get_workspace_generation_row(uid, generation_id)
    if not row:
        raise RuntimeError("MAGI-2 generation row not found")
    resolution = request.get("resolution", "1080p")
    if resolution == "4K" and row.get("task_id"):
        from queue_redis import reliable_job_was_enqueued

        handed_off = await reliable_job_was_enqueued(queue_name=EXPORT_QUEUE, job_id=generation_id)
        if handed_off is None:
            raise transport.ToAPIsPending("MAGI-2 export handoff could not be verified")
        if handed_off:
            return True
    if row["status"] in {"completed", "failed", "cancelled"}:
        return False
    model = job.get("model", magi2.MODEL)
    if model not in (magi2.MODEL, magi2.MODEL_25, muse.MODEL) or model != (row.get("model") or magi2.MODEL):
        raise RuntimeError("MAGI generation model does not match the queued job")
    if not os.getenv(transport.PROFILES[model].key_env, "").strip():
        raise transport.ToAPIsPending("MAGI-2 provider key is missing on the worker")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise transport.ToAPIsPending("MAGI-2 video tools are missing on the worker")
    if model == muse.MODEL:
        tokens = muse.token_price(request["duration"])
        if type(job.get("cost_tokens")) is not int or job["cost_tokens"] != tokens:
            raise ValueError("Invalid Muse Video 2 queued price")
    else:
        tokens = magi2.queued_token_price(request["duration"], job.get("cost_tokens"), model=model,
                                         reference_ms=request.get("reference_ms", 0))
    refund_message = f" Возврат на баланс: {tokens} ток."
    fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    if row.get("error_code") == "moderation_refund_pending":
        import video_moderation as moderation
        await _refund(ww, uid, generation_id, tokens, fingerprint,
                      moderation.VideoModerationDenied(row["error_message"]))
        return False
    charge = await asyncio.to_thread(_settle, ww, uid, generation_id, tokens, fingerprint, "charge")
    if charge == "insufficient_balance":
        ww._mark_workspace_generation_failed(generation_id, "Недостаточно токенов.", error_code="insufficient_balance")
        return
    if charge == "already_refunded":
        ww._mark_workspace_generation_failed(
            generation_id, "ToAPIs отклонил задачу." + refund_message, error_code="provider_error",
        )
        return
    if charge not in {"charged", "already_charged"}:
        raise RuntimeError("MAGI-2 debit was not confirmed")

    async def persist_task(task_id):
        ww._update_workspace_generation(generation_id, {"task_id": task_id, "status": "processing"})

    try:
        url = await transport.run(
            request, job_id=generation_id, on_task_id=persist_task, model=model,
        )
        if resolution == "4K" and export_queue_enabled():
            export_job = {
                "kind": "magi2_4k_export", "job_id": generation_id, "model": model,
                "generation_id": generation_id, "user_id": uid,
                "cost_tokens": tokens, "billing_fingerprint": fingerprint,
            }
            if job.get("telegram_chat_id") is not None:
                export_job["telegram_chat_id"] = job["telegram_chat_id"]
            await transport.enqueue(export_job, EXPORT_QUEUE)
            return True
        options = {"require_audio": True} if model == muse.MODEL else {}
        await _archive_exact_video(ww, uid, generation_id, url, request["duration"], resolution, **options)
    except (transport.ToAPIsFailed, InvalidMagi2Video, VideoModerationDenied) as exc:
        await _refund(ww, uid, generation_id, tokens, fingerprint, exc)
    return False


async def process_export(job):
    from app.routers import web_workspace_api as ww

    uid = int(job["user_id"])
    generation_id = job["generation_id"]
    row = ww.get_workspace_generation_row(uid, generation_id)
    model = job.get("model") or magi2.MODEL
    if (not row or model not in (magi2.MODEL, magi2.MODEL_25, muse.MODEL)
            or row.get("model") != model or row.get("resolution") != "4K"):
        raise RuntimeError("MAGI-2 export generation does not match the job")
    if row["status"] in {"completed", "failed", "cancelled"}:
        return row["status"] != "cancelled"
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise transport.ToAPIsPending("MAGI-2 video tools are missing on the export worker")
    if row.get("error_code") == "moderation_refund_pending":
        import video_moderation as moderation
        await _refund(ww, uid, generation_id, int(job["cost_tokens"]), job["billing_fingerprint"],
                      moderation.VideoModerationDenied(row["error_message"]))
        return True
    try:
        url = await transport.resume(row["task_id"], model=model)
        options = {"require_audio": True} if model == muse.MODEL else {}
        await _archive_exact_video(ww, uid, generation_id, url, int(row["duration_sec"]), "4K", **options)
    except (transport.ToAPIsFailed, InvalidMagi2Video, VideoModerationDenied) as exc:
        await _refund(ww, uid, generation_id, int(job["cost_tokens"]), job["billing_fingerprint"], exc)
    return True
