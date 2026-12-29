from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Callable, Dict, List, Optional

import httpx

from nano_banana_2_piapi import handle_nano_banana_2
from nano_banana_pro_new_kie import handle_nano_banana_pro_new
from nano_banana_2_lite_kie import handle_nano_banana_2_lite
from gpt_image_2_kie import handle_gpt_image_2_kie
from gpt_image_26_kie import GPTImage26KIEPendingError, handle_gpt_image_26_kie
from nano_banana_3_kie import handle_nano_banana_3_kie
from nano_banana_3_billing import (
    Charge as NB3Charge,
    refund_once as refund_nb3_once,
    verify_existing_charge as verify_nb3_charge,
)
from seedream_5_pro_kie import handle_seedream_5_pro_kie
from billing_db import add_tokens, ledger_ref_exists
from wan3_billing import refund_wan3_once, mark_wan3_refund_reconciled, patch_wan3_charge_meta

from wan3_kie import (
    Wan3KieError,
    Wan3TaskFailedError,
    Wan3TaskPendingError,
    normalize_wan3_aspect_ratio,
    normalize_wan3_duration,
    normalize_wan3_resolution,
    run_wan3_video,
    upload_wan3_reference_bytes,
)
from free_plan_limits import FEATURE_TTS, release_free_usage
from grok_video_replicate import (
    GROK_LEGACY_MODEL,
    GrokVideoError,
    GrokTaskPendingError,
    GrokTaskFailedError,
    is_grok15_model,
    normalize_grok15_aspect_ratio,
    normalize_grok15_duration,
    normalize_grok15_resolution,
    normalize_grok_aspect_ratio,
    normalize_grok_duration,
    normalize_grok_model,
    normalize_grok_provider_mode,
    normalize_grok_resolution,
    run_grok15_image_to_video,
    run_grok_image_to_video,
    run_grok_text_to_video,
)
from gemini_omni_video import (
    GeminiOmniVideoError,
    KIE_OMNI_VIDEO_EDIT_MAX_DURATION_SEC,
    normalize_gemini_omni_aspect_ratio,
    normalize_gemini_omni_duration,
    normalize_gemini_omni_mode,
    normalize_gemini_omni_resolution,
    run_gemini_omni_video,
)
from veo31_fast_relax_kie import (
    Veo31FastRelaxError,
    Veo31FastRelaxPendingError,
    Veo31FastRelaxTaskFailedError,
    normalize_veo31_fast_relax_aspect_ratio,
    normalize_veo31_fast_relax_duration,
    normalize_veo31_fast_relax_resolution,
    run_veo31_fast_relax,
)
from kling3_turbo_kie import (
    Kling3TurboKieError,
    Kling3TurboSubmissionUnknownError,
    Kling3TurboTaskFailedError,
    Kling3TurboTaskPendingError,
    normalize_kling3_turbo_aspect_ratio,
    normalize_kling3_turbo_duration,
    normalize_kling3_turbo_mode,
    normalize_kling3_turbo_resolution,
    run_kling3_turbo_task_and_wait,
)
from app.routers import web_workspace_api as ww
WorkspaceMusicSubmissionUnknownError = ww.WorkspaceMusicSubmissionUnknownError
from app.services.workspace_storage_urls import workspace_storage_download_url
from app.services.legnext_midjourney import (
    LegnextMidjourneyError,
    create_midjourney_diffusion,
    create_midjourney_reroll,
    create_midjourney_variation,
    get_midjourney_job,
)
from app.services.video_editor_service import (
    build_workspace_video_access_urls,
    get_workspace_upload_row,
)
from kling3_kie_flow import (
    Kling3KieError,
    Kling3KieSubmissionUnknownError,
    create_kling3_kie_task,
    extract_kling3_kie_task_id,
    get_kling3_kie_task,
    normalize_kling3_kie_task,
)


class Seedance25SubmissionUnknownError(RuntimeError):
    """KIE createTask outcome is unknown and must be reconciled, never replayed."""


TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
_TELEGRAM_API_BASE_RAW = (os.getenv("TELEGRAM_API_BASE") or "").strip()


def _telegram_method_url(method: str) -> str:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    raw = _TELEGRAM_API_BASE_RAW.rstrip("/")
    if raw:
        if TELEGRAM_BOT_TOKEN in raw:
            return f"{raw}/{method}"
        if raw.endswith("/bot"):
            return f"{raw}{TELEGRAM_BOT_TOKEN}/{method}"
        if raw.endswith("/bot/"):
            return f"{raw}{TELEGRAM_BOT_TOKEN}/{method}"
        if raw.endswith("/bot" + TELEGRAM_BOT_TOKEN):
            return f"{raw}/{method}"
    return f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"


async def _tg_post(method: str, *, json_payload: Optional[Dict[str, Any]] = None, data: Optional[Dict[str, Any]] = None) -> None:
    url = _telegram_method_url(method)
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(url, json=json_payload, data=data)
    if resp.status_code >= 400:
        raise RuntimeError(f"Telegram {method} HTTP {resp.status_code}: {resp.text[:800]}")
    try:
        payload = resp.json()
    except Exception:
        return
    if isinstance(payload, dict) and not payload.get("ok", False):
        raise RuntimeError(f"Telegram {method} error: {payload}")


async def _tg_send_message(chat_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> None:
    payload: Dict[str, Any] = {"chat_id": int(chat_id), "text": str(text or "")}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    await _tg_post("sendMessage", json_payload=payload)


async def _tg_send_audio_bytes(
    chat_id: int,
    audio_bytes: bytes,
    *,
    filename: str = "tts.mp3",
    caption: Optional[str] = None,
    reply_markup: Optional[Dict[str, Any]] = None,
) -> None:
    if not audio_bytes:
        raise RuntimeError("Empty audio bytes for sendAudio")
    data: Dict[str, str] = {"chat_id": str(int(chat_id))}
    if caption:
        data["caption"] = str(caption)
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    files = {"audio": (filename, audio_bytes, "audio/mpeg")}
    async with httpx.AsyncClient(timeout=240.0) as client:
        resp = await client.post(_telegram_method_url("sendAudio"), data=data, files=files)
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    if resp.status_code >= 400 or (isinstance(payload, dict) and not payload.get("ok", False)):
        detail = (payload.get("description") if isinstance(payload, dict) else "") or resp.text[:800]
        # Fallback: send as document when Telegram refuses the audio metadata.
        data_doc = dict(data)
        files_doc = {"document": (filename, audio_bytes, "audio/mpeg")}
        async with httpx.AsyncClient(timeout=240.0) as client:
            doc_resp = await client.post(_telegram_method_url("sendDocument"), data=data_doc, files=files_doc)
        try:
            doc_payload = doc_resp.json()
        except Exception:
            doc_payload = {}
        if doc_resp.status_code >= 400 or (isinstance(doc_payload, dict) and not doc_payload.get("ok", False)):
            doc_detail = (doc_payload.get("description") if isinstance(doc_payload, dict) else "") or doc_resp.text[:800]
            raise RuntimeError(f"Telegram sendAudio failed: {detail}; sendDocument failed: {doc_detail}")


async def _tg_send_video_url(chat_id: int, video_url: str, caption: Optional[str] = None) -> None:
    payload: Dict[str, Any] = {"chat_id": int(chat_id), "video": str(video_url or "").strip()}
    if caption:
        payload["caption"] = str(caption)
    try:
        await _tg_post("sendVideo", json_payload=payload)
    except Exception:
        await _tg_send_message(chat_id, f"✅ Видео готово: {video_url}")


def _telegram_file_url(file_path: str) -> str:
    path = str(file_path or "").lstrip("/")
    if not path:
        raise RuntimeError("Telegram getFile returned empty file_path")
    raw = _TELEGRAM_API_BASE_RAW.rstrip("/")
    if raw:
        token_marker = f"/bot{TELEGRAM_BOT_TOKEN}"
        if token_marker in raw:
            root = raw.split(token_marker, 1)[0].rstrip("/")
        elif raw.endswith("/bot"):
            root = raw[:-4].rstrip("/")
        else:
            root = raw
        return f"{root}/file/bot{TELEGRAM_BOT_TOKEN}/{path}"
    return f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{path}"


async def _tg_get_file_info(file_id: str) -> Dict[str, Any]:
    file_id = str(file_id or "").strip()
    if not file_id:
        raise RuntimeError("Telegram file_id is empty")
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(_telegram_method_url("getFile"), json={"file_id": file_id})
    try:
        payload = resp.json()
    except Exception:
        payload = {}
    if resp.status_code >= 400 or not isinstance(payload, dict) or not payload.get("ok"):
        detail = (payload.get("description") if isinstance(payload, dict) else "") or resp.text[:800]
        raise RuntimeError(f"Telegram getFile failed: {detail}")
    result = payload.get("result") or {}
    if not isinstance(result, dict) or not str(result.get("file_path") or "").strip():
        raise RuntimeError("Telegram getFile returned no file_path")
    return result


async def _tg_download_file_id(file_id: str, *, timeout: float = 600.0) -> tuple[bytes, str]:
    info = await _tg_get_file_info(file_id)
    file_path = str(info.get("file_path") or "").strip()
    raw = await _download_bytes(_telegram_file_url(file_path), timeout=timeout)
    if not raw:
        raise RuntimeError("Telegram file is empty")
    return raw, file_path


async def _download_bytes(url: str, *, timeout: float = 300.0) -> bytes:
    target = workspace_storage_download_url(str(url or "").strip())
    if not target:
        raise RuntimeError("Empty file url")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(target)
        resp.raise_for_status()
        return resp.content


async def _download_optional_bytes(url: Optional[str], *, timeout: float = 300.0) -> Optional[bytes]:
    if not str(url or "").strip():
        return None
    return await _download_bytes(str(url), timeout=timeout)


def _workspace_upload_url(user_id: int, upload_id: str) -> str:
    row = get_workspace_upload_row(int(user_id), str(upload_id))
    if not row:
        raise RuntimeError(f"Workspace upload not found: {upload_id}")
    access = build_workspace_video_access_urls(
        storage_path=row.get("storage_path"),
        fallback_url=row.get("download_url") or row.get("video_url"),
        expires_in=3600,
    )
    url = str(access.get("download_url") or access.get("video_url") or "").strip()
    if not url:
        raise RuntimeError(f"Workspace upload URL missing: {upload_id}")
    return url


async def process_workspace_video_job(job: Dict[str, Any], on_provider_task_id: Optional[Callable[[str], Any]] = None) -> bool:
    generation_id = str(job.get("generation_id") or "").strip()
    user_id = int(job.get("user_id") or 0)
    if not generation_id or not user_id:
        raise RuntimeError("workspace_video_run job missing generation_id/user_id")

    ww._update_workspace_generation(generation_id, {"status": "processing", "error_message": None, "updated_at": ww._utc_now_iso()})

    provider_name = str(job.get("provider") or "").strip()
    start_frame_url = str(job.get("start_frame_url") or "").strip() or None
    start_frame = None if provider_name in {"grok", "happywan"} else await _download_optional_bytes(start_frame_url)
    end_frame = await _download_optional_bytes(job.get("end_frame_url"))
    last_frame = None if provider_name == "happywan" else await _download_optional_bytes(job.get("last_frame_url"))
    avatar_image = await _download_optional_bytes(job.get("avatar_image_url"))

    motion_video = None
    motion_video_upload_id = str(job.get("motion_video_upload_id") or "").strip()
    if motion_video_upload_id:
        motion_video = await _download_bytes(_workspace_upload_url(user_id, motion_video_upload_id), timeout=600.0)

    reference_image_urls_direct = [str(url or "").strip() for url in (job.get("reference_image_urls") or []) if str(url or "").strip()]
    reference_images: List[bytes] = []
    reference_audio_clips: List[bytes] = []
    reference_video_clips: List[bytes] = []
    reference_audio_urls_direct: List[str] = []
    reference_video_urls_direct: List[str] = []

    if provider_name in {"seedance25", "wan3", "happywan"}:
        # KIE refs are already persisted before the job is queued. Pass
        # URLs through directly so this worker does not download up to hundreds
        # of MB into RAM and then keep those bytes alive during KIE polling.
        for upload_id in job.get("reference_audio_upload_ids") or []:
            target_id = str(upload_id or "").strip()
            if target_id:
                reference_audio_urls_direct.append(_workspace_upload_url(user_id, target_id))
        for upload_id in job.get("reference_video_upload_ids") or []:
            target_id = str(upload_id or "").strip()
            if target_id:
                reference_video_urls_direct.append(_workspace_upload_url(user_id, target_id))
    else:
        if provider_name != "google":
            for url in reference_image_urls_direct:
                reference_images.append(await _download_bytes(url))
        for upload_id in job.get("reference_audio_upload_ids") or []:
            target_id = str(upload_id or "").strip()
            if not target_id:
                continue
            reference_audio_clips.append(await _download_bytes(_workspace_upload_url(user_id, target_id), timeout=600.0))
        for upload_id in job.get("reference_video_upload_ids") or []:
            target_id = str(upload_id or "").strip()
            if not target_id:
                continue
            reference_video_clips.append(await _download_bytes(_workspace_upload_url(user_id, target_id), timeout=600.0))

    print("[switchx worker job]", {
        "generation_id": generation_id,
        "provider": str(job.get("provider") or "").strip(),
        "alpha_mode": str(job.get("switchx_alpha_mode") or "").strip() or None,
        "select_mask_url": str(job.get("switchx_select_mask_url") or "").strip() or None,
        "reference_image_url": str(job.get("reference_image_url") or "").strip() or None,
        "source_video_upload_id": str(job.get("source_video_upload_id") or "").strip() or None,
    }, flush=True)

    result = await ww._run_workspace_video_job(
        generation_id=generation_id,
        user_id=user_id,
        provider=provider_name,
        model=str(job.get("model") or "").strip(),
        mode=str(job.get("mode") or "").strip(),
        prompt=str(job.get("prompt") or ""),
        duration=int(job.get("duration") or 0),
        resolution=str(job.get("resolution") or "").strip(),
        aspect_ratio=str(job.get("aspect_ratio") or "").strip() or ("adaptive" if provider_name == "happywan" else "16:9"),
        enable_audio=bool(job.get("enable_audio")),
        quality=str(job.get("quality") or "pro").strip().lower() or "pro",
        provider_mode=str(job.get("provider_mode") or "normal").strip().lower() or "normal",
        start_frame=start_frame,
        start_frame_url=start_frame_url,
        last_frame_url=str(job.get("last_frame_url") or "").strip() or None,
        end_frame=end_frame,
        last_frame=last_frame,
        avatar_image=avatar_image,
        motion_video=motion_video,
        reference_images=reference_images,
        reference_audio_clips=reference_audio_clips,
        reference_video_clips=reference_video_clips,
        source_video_upload_id=str(job.get("source_video_upload_id") or "").strip() or None,
        reference_image_url=str(job.get("reference_image_url") or "").strip() or None,
        reference_image_urls_direct=reference_image_urls_direct if provider_name in {"google", "seedance25", "wan3", "happywan"} else None,
        reference_audio_urls_direct=reference_audio_urls_direct if provider_name in {"seedance25", "wan3", "happywan"} else None,
        reference_video_urls_direct=reference_video_urls_direct if provider_name in {"seedance25", "wan3", "happywan"} else None,
        reference_link_urls_direct=[str(x or "").strip() for x in (job.get("reference_link_urls") or []) if str(x or "").strip()] if provider_name == "wan3" else None,
        reference_file_urls_direct=[str(x or "").strip() for x in (job.get("reference_file_urls") or []) if str(x or "").strip()] if provider_name == "wan3" else None,
        measured_video_seconds=[float(x) for x in (job.get("reference_video_durations_sec") or [])],
        measured_audio_seconds=[float(x) for x in (job.get("reference_audio_durations_sec") or [])],
        initial_submission=bool(job.get("initial_submission")),
        tier=str(job.get("tier") or "standard").strip().lower() or "standard",
        job_id=str(job.get("job_id") or generation_id),
        happywan_charge=job.get("happywan_charge") if isinstance(job.get("happywan_charge"), dict) else None,
        switchx_alpha_mode=str(job.get("switchx_alpha_mode") or "").strip() or None,
        switchx_select_mask_url=str(job.get("switchx_select_mask_url") or "").strip() or None,
        charge_tokens=int(job.get("charge_tokens") or 0),
        charge_ref_id=str(job.get("charge_ref_id") or ""),
        refund_reason=str(job.get("refund_reason") or "workspace_video_refund"),
        resume_task_id=str(job.get("resume_task_id") or ""),
        provider_task_id_callback=on_provider_task_id,
    )
    return bool(result)


async def process_workspace_switchx_ref_job(job: Dict[str, Any]) -> None:
    generation_id = str(job.get("generation_id") or "").strip()
    user_id = int(job.get("user_id") or 0)
    upload_id = str(job.get("source_video_upload_id") or "").strip()
    prompt = str(job.get("prompt") or "").strip()
    safety_level = str(job.get("safety_level") or "high").strip().lower() or "high"
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "")
    refund_reason = str(job.get("refund_reason") or "nano_banana_pro_refund")
    if not generation_id or not user_id or not upload_id:
        raise RuntimeError("workspace_switchx_ref_run job missing generation_id/user_id/source_video_upload_id")

    try:
        ww._update_workspace_image_generation(
            generation_id,
            {"status": "processing", "error_message": None, "error_code": None, "updated_at": ww._utc_now_iso()},
        )
        source_url = _workspace_upload_url(user_id, upload_id)
        local_source_path = ""
        try:
            local_source_path, _, _ = await ww._download_video_to_tempfile(source_url)
            frame_bytes = ww.extract_first_frame_bytes(local_source_path, format="png")
        finally:
            if local_source_path:
                try:
                    os.remove(local_source_path)
                except Exception:
                    pass
        before_url = ww._upload_workspace_input_image(
            user_id,
            frame_bytes,
            filename="switchx_first_frame.png",
            slot="switchx_first_frame",
        )
        ww._update_workspace_image_generation(
            generation_id,
            {"source_image_url": before_url, "before_image_url": before_url, "updated_at": ww._utc_now_iso()},
        )
        out_bytes, ext = await ww._workspace_run_nano_banana_pro_site(
            user_id=user_id,
            prompt=prompt,
            source_image_bytes=frame_bytes,
            source_filename="switchx_first_frame.png",
            resolution=str(job.get("resolution") or "2K"),
            aspect_ratio=str(job.get("aspect_ratio") or "match_input_image"),
            safety_level=safety_level,
        )
        output_path = ww._workspace_image_output_path(user_id, ext)
        image_url = ww.upload_bytes_to_supabase(output_path, out_bytes, ww._workspace_image_content_type(ext))
        now_iso = ww._utc_now_iso()
        ww._update_workspace_image_generation(
            generation_id,
            {
                "status": "completed",
                "storage_path": output_path,
                "image_url": image_url,
                "download_url": image_url,
                "file_size_bytes": len(out_bytes or b""),
                "mime_type": ww._workspace_image_content_type(ext),
                "error_code": None,
                "error_message": None,
                "updated_at": now_iso,
                "completed_at": now_iso,
            },
        )
    except Exception as e:
        if charge_tokens > 0:
            try:
                add_tokens(user_id, charge_tokens, reason=refund_reason, ref_id=charge_ref_id or None, meta={"origin": "workspace_switchx_ref", "generation_id": generation_id, "error": str(e)[:300]})
            except TypeError:
                add_tokens(user_id, charge_tokens, reason=refund_reason)
            except Exception:
                pass
        ww._mark_workspace_image_generation_failed(generation_id, str(e), error_code="provider_error")



async def process_tg_wan3_video_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Run one Telegram Wan 3.0 job through KIE without ever sharing Seedance slots.

    A persisted KIE taskId is the recovery boundary. After task creation, any
    unknown/local error is retryable and must not refund or create a second task.
    Explicit KIE `fail` is terminal and is refunded atomically exactly once.
    """
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    if not chat_id or not user_id:
        raise RuntimeError("tg_wan3_video_run job missing chat_id/user_id")

    mode = str(job.get("mode") or "text_to_video").strip().lower()
    prompt = str(job.get("prompt") or "").strip()
    resolution = normalize_wan3_resolution(job.get("resolution") or "720p")
    duration = normalize_wan3_duration(job.get("duration") or 5)
    aspect_ratio = normalize_wan3_aspect_ratio(job.get("aspect_ratio") or "adaptive")
    enable_audio = bool(job.get("enable_audio", True))
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "wan3_video_refund").strip() or "wan3_video_refund"
    known_task_id = str(job.get("resume_task_id") or "").strip()
    provider_video_url = ""

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task_id = str(task_id or "").strip()
        if not task_id:
            return
        known_task_id = task_id
        if on_provider_task_id:
            result = on_provider_task_id(task_id)
            if hasattr(result, "__await__"):
                await result

    async def _refund(stage: str, error: BaseException) -> bool:
        if charge_tokens <= 0:
            return False
        return bool(await asyncio.to_thread(
            refund_wan3_once,
            user_id,
            charge_tokens,
            reason=refund_reason,
            ref_id=charge_ref_id,
            meta={"origin": "telegram_wan3", "stage": stage, "error": str(error)[:300]},
        ))

    def _check_ref(raw: bytes, file_path: str, kind: str) -> None:
        name = str(file_path or "").lower()
        size = len(raw or b"")
        if kind in {"image", "frame"}:
            if size > 20 * 1024 * 1024:
                raise Wan3KieError("Wan 3.0 image reference maximum is 20 MB")
            if not name.endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp")):
                raise Wan3KieError("Wan 3.0 image reference must be JPG, PNG, WEBP or BMP")
        elif kind == "video":
            if size > 100 * 1024 * 1024:
                raise Wan3KieError("Wan 3.0 video reference maximum is 100 MB")
            if not name.endswith((".mp4", ".mov")):
                raise Wan3KieError("Wan 3.0 video reference must be MP4 or MOV")
        elif kind == "audio":
            if size > 15 * 1024 * 1024:
                raise Wan3KieError("Wan 3.0 audio reference maximum is 15 MB")
            if not name.endswith((".mp3", ".wav")):
                raise Wan3KieError("Wan 3.0 audio reference must be MP3 or WAV")

    try:
        if known_task_id:
            provider_video_url = await run_wan3_video(
                user_id=user_id, prompt=prompt or "resume", resolution=resolution, duration=duration,
                aspect_ratio=aspect_ratio, audio=enable_audio, resume_task_id=known_task_id,
                on_task_id=_persist_task_id,
            )
        else:
            first_frame = None
            last_frame = None
            image_urls: List[str] = []
            video_urls: List[str] = []
            audio_urls: List[str] = []

            if mode == "image_to_video":
                frame_ids = [str(x or "").strip() for x in (job.get("image_file_ids") or []) if str(x or "").strip()][:2]
                if not frame_ids:
                    raise Wan3KieError("Wan 3.0 First / Last Frame requires the first image")
                first_frame, first_name = await _tg_download_file_id(frame_ids[0])
                _check_ref(first_frame, first_name, "frame")
                if len(frame_ids) > 1:
                    last_frame, last_name = await _tg_download_file_id(frame_ids[1])
                    _check_ref(last_frame, last_name, "frame")
            elif mode == "omni_reference":
                image_ids = [str(x or "").strip() for x in (job.get("image_file_ids") or []) if str(x or "").strip()][:10]
                video_ids = [str(x or "").strip() for x in (job.get("video_file_ids") or []) if str(x or "").strip()][:5]
                audio_ids = [str(x or "").strip() for x in (job.get("audio_file_ids") or []) if str(x or "").strip()][:5]
                if not (image_ids or video_ids or audio_ids):
                    raise Wan3KieError("Wan 3.0 Omni Reference requires at least one reference")

                # Upload sequentially. At most one Telegram source file is held in RAM
                # at a time, which matters for 100 MB video references.
                for idx, file_id in enumerate(image_ids, start=1):
                    raw, file_path = await _tg_download_file_id(file_id)
                    _check_ref(raw, file_path, "image")
                    image_urls.append(upload_wan3_reference_bytes(user_id, "image", idx, raw, filename=file_path))
                    del raw
                for idx, file_id in enumerate(video_ids, start=1):
                    raw, file_path = await _tg_download_file_id(file_id, timeout=900.0)
                    _check_ref(raw, file_path, "video")
                    video_urls.append(upload_wan3_reference_bytes(user_id, "video", idx, raw, filename=file_path))
                    del raw
                for idx, file_id in enumerate(audio_ids, start=1):
                    raw, file_path = await _tg_download_file_id(file_id)
                    _check_ref(raw, file_path, "audio")
                    audio_urls.append(upload_wan3_reference_bytes(user_id, "audio", idx, raw, filename=file_path))
                    del raw
            elif mode != "text_to_video":
                raise Wan3KieError(f"Unsupported Wan 3.0 mode: {mode}")

            provider_video_url = await run_wan3_video(
                user_id=user_id,
                prompt=prompt,
                resolution=resolution,
                duration=duration,
                aspect_ratio=aspect_ratio,
                audio=enable_audio,
                first_frame=first_frame,
                last_frame=last_frame,
                reference_image_urls=image_urls,
                reference_video_urls=video_urls,
                reference_audio_urls=audio_urls,
                on_task_id=_persist_task_id,
            )

        if not provider_video_url:
            raise Wan3TaskPendingError(f"Wan 3.0 returned no result URL for taskId={known_task_id or 'unknown'}")
        try:
            await _tg_send_video_url(chat_id, provider_video_url, caption="✅ Wan 3.0 готов")
        except Exception as exc:
            # Provider already succeeded. Retry delivery using the same taskId; never refund.
            raise Wan3TaskPendingError(f"Wan 3.0 result delivery needs retry: {exc}") from exc
        return True

    except Wan3TaskPendingError:
        raise
    except Wan3TaskFailedError as exc:
        # Explicit provider terminal failure. Refund is idempotent; delivery errors
        # after refund do not justify another provider generation.
        await _refund("provider_terminal_fail", exc)
        try:
            await _tg_send_message(chat_id, f"❌ Wan 3.0 не смог создать видео. Токены возвращены.\n{str(exc)[:700]}")
        except Exception:
            pass
        return False
    except Exception as exc:
        if known_task_id or provider_video_url:
            raise Wan3TaskPendingError(
                f"Wan 3.0 task/result needs retry without refund; taskId={known_task_id or 'unknown'}: {exc}"
            ) from exc
        # No provider task exists, so a local/pre-create failure is safe to refund.
        await _refund("before_provider_task", exc)
        try:
            await _tg_send_message(chat_id, f"❌ Wan 3.0: {str(exc)[:800]}\nТокены возвращены.")
        except Exception:
            pass
        return False



async def process_tg_happywan_video_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Process a Telegram HappyWan task from the dedicated reliable queue."""
    from pathlib import Path
    from video_duration import get_duration_seconds_from_bytes
    from happywan_billing import (
        get_happywan_charge_amount,
        is_happywan_provider_submission_started,
        mark_happywan_refund_reconciled,
        refund_happywan_once,
    )
    from happywan_kie import (
        HappyWanKieError,
        HappyWanTaskFailedError,
        HappyWanTaskPendingError,
        normalize_happywan_aspect_ratio,
        normalize_happywan_duration,
        normalize_happywan_resolution,
        run_happywan_video,
        upload_happywan_reference_bytes,
    )

    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    job_id = str(job.get("job_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge = job.get("happywan_charge")
    if not chat_id or not user_id or not job_id or not charge_ref_id or not isinstance(charge, dict):
        raise RuntimeError("tg_happywan_video_run missing chat/user/job/charge data")

    mode = str(job.get("mode") or "text_to_video").strip().lower()
    prompt = str(job.get("prompt") or "").strip()
    resolution = normalize_happywan_resolution(job.get("resolution") or "720P")
    duration = normalize_happywan_duration(job.get("duration") or 5)
    aspect_ratio = normalize_happywan_aspect_ratio(job.get("aspect_ratio") or "adaptive")
    enable_audio = bool(job.get("enable_audio", True))
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
    initial_submission = bool(job.get("initial_submission", False))

    async def _persist_task_id(task_id: str) -> None:
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("HappyWan returned an empty taskId")
        nonlocal known_task_id
        known_task_id = task
        if on_provider_task_id is None:
            raise RuntimeError("HappyWan reliable worker has no taskId persistence callback")
        result = on_provider_task_id(task)
        if hasattr(result, "__await__"):
            await result

    async def _refund(stage: str, error: BaseException) -> None:
        if charge_tokens <= 0 or not charge_ref_id:
            raise RuntimeError("HappyWan refund requires original charge amount and ref_id")
        recorded = await asyncio.to_thread(get_happywan_charge_amount, user_id, ref_id=charge_ref_id)
        if recorded is None or int(recorded) != charge_tokens:
            raise RuntimeError("HappyWan original charge could not be verified for refund")
        await asyncio.to_thread(
            refund_happywan_once,
            charge,
            meta={"origin": "telegram_happywan", "job_id": job_id,
                  "stage": stage, "error": str(error)[:300]},
        )
        marked = await asyncio.to_thread(
            mark_happywan_refund_reconciled,
            charge_ref_id,
            stage=f"telegram_{stage}",
        )
        if not marked:
            raise RuntimeError("HappyWan refund ledger exists but recovery marker was not closed")

    try:
        first_frame = None
        last_frame = None
        image_urls: List[str] = []
        video_urls: List[str] = []
        audio_urls: List[str] = []
        video_seconds: List[int] = []
        audio_seconds: List[int] = []

        if not known_task_id:
            if mode == "image_to_video":
                frame_ids = [str(x or "").strip() for x in (job.get("image_file_ids") or []) if str(x or "").strip()][:2]
                if not frame_ids:
                    raise HappyWanKieError("HappyWan First / Last Frame requires the first image")
                first_frame, _first_name = await _tg_download_file_id(frame_ids[0])
                if len(frame_ids) > 1:
                    last_frame, _last_name = await _tg_download_file_id(frame_ids[1])
            elif mode in {"omni_reference", "reference", "video_edit", "video_extend", "edit", "extend"}:
                image_ids = [str(x or "").strip() for x in (job.get("image_file_ids") or []) if str(x or "").strip()][:50]
                video_ids = [str(x or "").strip() for x in (job.get("video_file_ids") or []) if str(x or "").strip()][:10]
                audio_ids = [str(x or "").strip() for x in (job.get("audio_file_ids") or []) if str(x or "").strip()][:10]
                if mode in {"video_edit", "video_extend", "edit", "extend"} and len(video_ids) != 1:
                    raise HappyWanKieError("HappyWan Edit / Extend requires exactly one source video")
                if mode in {"omni_reference", "reference"} and not (image_ids or video_ids or audio_ids):
                    raise HappyWanKieError("HappyWan Reference mode requires at least one reference")

                for idx, file_id in enumerate(image_ids, start=1):
                    raw, filename = await _tg_download_file_id(file_id)
                    image_urls.append(await asyncio.to_thread(
                        upload_happywan_reference_bytes, user_id, "image", idx, raw, filename=filename
                    ))
                    del raw
                for idx, file_id in enumerate(video_ids, start=1):
                    raw, filename = await _tg_download_file_id(file_id, timeout=900.0)
                    seconds = get_duration_seconds_from_bytes(raw, suffix=Path(filename or "reference.mp4").suffix or ".mp4")
                    video_seconds.append(seconds)
                    video_urls.append(await asyncio.to_thread(
                        upload_happywan_reference_bytes, user_id, "video", idx, raw, filename=filename
                    ))
                    del raw
                for idx, file_id in enumerate(audio_ids, start=1):
                    raw, filename = await _tg_download_file_id(file_id, timeout=600.0)
                    seconds = get_duration_seconds_from_bytes(raw, suffix=Path(filename or "reference.mp3").suffix or ".mp3")
                    audio_seconds.append(seconds)
                    audio_urls.append(await asyncio.to_thread(
                        upload_happywan_reference_bytes, user_id, "audio", idx, raw, filename=filename
                    ))
                    del raw
            elif mode != "text_to_video":
                raise HappyWanKieError(f"Unsupported HappyWan Telegram mode: {mode}")

        provider_mode = {
            "text_to_video": "auto",
            "image_to_video": "auto",
            "omni_reference": "reference",
            "reference": "reference",
            "video_edit": "edit",
            "edit": "edit",
            "video_extend": "extend",
            "extend": "extend",
        }.get(mode)
        if not provider_mode:
            raise HappyWanKieError(f"Unsupported HappyWan Telegram mode: {mode}")
        if provider_mode == "edit":
            duration = -1

        video_url = await run_happywan_video(
            user_id=user_id,
            job_id=job_id,
            charge_ref_id=charge_ref_id,
            prompt=prompt,
            resolution=resolution,
            duration=duration,
            aspect_ratio=aspect_ratio,
            audio=enable_audio,
            mode=provider_mode,
            first_frame=first_frame,
            last_frame=last_frame,
            reference_image_urls=image_urls,
            reference_video_urls=video_urls,
            reference_audio_urls=audio_urls,
            measured_video_seconds=video_seconds,
            measured_audio_seconds=audio_seconds,
            on_task_id=_persist_task_id,
            resume_task_id=known_task_id,
            initial_submission=initial_submission,
        )
        if not video_url:
            raise HappyWanTaskPendingError(f"HappyWan returned no result URL for taskId={known_task_id or 'unknown'}")
        try:
            await _tg_send_video_url(chat_id, video_url, caption="✅ HappyWan готов")
        except Exception as exc:
            raise HappyWanTaskPendingError(f"HappyWan result delivery needs retry: {exc}") from exc
        return True

    except asyncio.CancelledError:
        raise
    except HappyWanTaskPendingError:
        raise
    except HappyWanTaskFailedError as exc:
        await _refund("provider_terminal_fail", exc)
        try:
            await _tg_send_message(chat_id, f"❌ HappyWan не смог создать видео. Токены возвращены.\\n{str(exc)[:700]}")
        except Exception:
            pass
        return False
    except Exception as exc:
        if known_task_id or await asyncio.to_thread(is_happywan_provider_submission_started, charge_ref_id):
            raise HappyWanTaskPendingError(
                f"HappyWan task needs retry without refund; taskId={known_task_id or 'unknown'}: {exc}"
            ) from exc
        await _refund("before_provider_task", exc)
        try:
            await _tg_send_message(chat_id, f"❌ HappyWan: {str(exc)[:800]}\\nТокены возвращены.")
        except Exception:
            pass
        return False


async def process_tg_seedance25_video_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Process a Telegram Seedance 2.5 reliable-queue job.

    A persisted KIE taskId is the recovery boundary. Explicit KIE terminal
    failure is refunded exactly once; uncertain createTask outcomes are raised
    for manual settlement rather than risking a second paid provider task.
    """
    from seedance_25_kie import (
        Seedance25KieError,
        Seedance25PromptValidationError,
        Seedance25RequestRejectedError,
        Seedance25TaskFailedError,
        Seedance25TaskPendingError,
        normalize_seedance25_model,
        validate_seedance25_prompt,
        run_seedance25_omni_reference_urls,
        run_seedance25_text_to_video,
        upload_seedance25_reference_bytes,
        wait_seedance25_task,
    )
    from seedance25_billing import get_seedance25_charge_amount, refund_seedance25_once

    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    if not chat_id or not user_id:
        raise RuntimeError("seedance25_video job missing chat_id/user_id")

    mode = str(job.get("mode") or "text_to_video").strip().lower()
    prompt = str(job.get("prompt") or "").strip()
    model = normalize_seedance25_model(job.get("seedance_model") or job.get("resolution") or "720p")
    duration = int(job.get("duration") or 5)
    aspect_ratio = str(job.get("aspect_ratio") or "adaptive").strip() or "adaptive"
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "seedance25_video_refund").strip()
    if refund_reason != "seedance25_video_refund":
        raise RuntimeError("Seedance 2.5 job has an invalid refund reason")
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
    provider_submission_started = False

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("KIE Seedance 2.5 returned an empty taskId")
        known_task_id = task
        if on_provider_task_id is None:
            raise RuntimeError("Seedance 2.5 reliable worker has no taskId persistence callback")
        result = on_provider_task_id(task)
        if hasattr(result, "__await__"):
            await result

    async def _refund_once(stage: str, error: BaseException) -> None:
        if charge_tokens <= 0 or not charge_ref_id:
            raise RuntimeError("Seedance 2.5 refund requires the original charge amount and ref_id")
        recorded = await asyncio.to_thread(get_seedance25_charge_amount, user_id, ref_id=charge_ref_id)
        if recorded is None or int(recorded) != charge_tokens:
            raise RuntimeError("Seedance 2.5 original charge could not be verified for refund")
        await asyncio.to_thread(
            refund_seedance25_once, user_id, charge_tokens, reason=refund_reason,
            ref_id=charge_ref_id,
            meta={"origin": "telegram_seedance25", "job_id": str(job.get("job_id") or ""),
                  "stage": stage, "error": str(error)[:300]},
        )

    def _validate_reference(raw: bytes, file_path: str, kind: str) -> None:
        name = str(file_path or "").lower()
        size = len(raw or b"")
        allowed = {
            "image": ((".jpg", ".jpeg", ".png", ".webp"), 20 * 1024 * 1024),
            "video": ((".mp4",), 100 * 1024 * 1024),
            "audio": ((".mp3", ".wav"), 15 * 1024 * 1024),
        }
        suffixes, max_size = allowed[kind]
        if not raw or size > max_size or not name.endswith(suffixes):
            raise Seedance25KieError(f"Invalid Seedance 2.5 {kind} reference file")

    try:
        if known_task_id:
            video_url = await wait_seedance25_task(known_task_id)
        else:
            prompt = validate_seedance25_prompt(prompt)
            image_urls: List[str] = []
            video_urls: List[str] = []
            audio_urls: List[str] = []
            if mode == "image_to_video":
                image_ids = [str(x or "").strip() for x in (job.get("image_file_ids") or []) if str(x or "").strip()][:1]
                if not image_ids:
                    raise Seedance25KieError("Seedance 2.5 Image to Video requires an image reference")
                raw, file_path = await _tg_download_file_id(image_ids[0])
                _validate_reference(raw, file_path, "image")
                image_urls.append(await asyncio.to_thread(upload_seedance25_reference_bytes, user_id, "image", 1, raw))
                del raw
            elif mode == "omni_reference":
                refs = (
                    ("image", job.get("image_file_ids") or [], image_urls, 30),
                    ("video", job.get("video_file_ids") or [], video_urls, 10),
                    ("audio", job.get("audio_file_ids") or [], audio_urls, 10),
                )
                for kind, raw_ids, target_urls, limit in refs:
                    selected_ids = [str(x or "").strip() for x in raw_ids if str(x or "").strip()][:limit]
                    for idx, file_id in enumerate(selected_ids, start=1):
                        raw, file_path = await _tg_download_file_id(file_id, timeout=900.0 if kind == "video" else 600.0)
                        _validate_reference(raw, file_path, kind)
                        target_urls.append(await asyncio.to_thread(
                            upload_seedance25_reference_bytes, user_id, kind, idx, raw
                        ))
                        del raw
                if not (image_urls or video_urls or audio_urls):
                    raise Seedance25KieError("Seedance 2.5 Omni Reference requires at least one reference")
            elif mode != "text_to_video":
                raise Seedance25KieError(f"Unsupported Seedance 2.5 mode: {mode}")

            provider_submission_started = True
            if mode == "text_to_video":
                video_url = await run_seedance25_text_to_video(
                    model=model, prompt=prompt, duration=duration, aspect_ratio=aspect_ratio,
                    on_task_id=_persist_task_id,
                )
            else:
                video_url = await run_seedance25_omni_reference_urls(
                    user_id=user_id, model=model, prompt=prompt, duration=duration,
                    aspect_ratio=aspect_ratio, reference_image_urls=image_urls,
                    reference_video_urls=video_urls, reference_audio_urls=audio_urls,
                    on_task_id=_persist_task_id,
                )

        if not video_url:
            raise Seedance25TaskPendingError(
                f"Seedance 2.5 returned no result URL for taskId={known_task_id or 'unknown'}"
            )
        await _tg_send_video_url(chat_id, video_url, caption="✅ Seedance 2.5 готов")
        return True

    except asyncio.CancelledError:
        raise
    except Seedance25TaskPendingError:
        raise
    except Seedance25TaskFailedError as exc:
        await _refund_once("provider_terminal_fail", exc)
        try:
            await _tg_send_message(chat_id, f"❌ Seedance 2.5 не смог создать видео. Токены возвращены.\\n{str(exc)[:700]}")
        except Exception:
            pass
        return False
    except Seedance25PromptValidationError as exc:
        if known_task_id:
            raise Seedance25TaskPendingError(
                f"Seedance 2.5 existing task needs retry after local validation error: {exc}"
            ) from exc
        await _refund_once("prompt_validation", exc)
        try:
            await _tg_send_message(
                chat_id,
                f"❌ Промпт не прошёл проверку Seedance 2.5. Токены возвращены.\\n{str(exc)[:700]}",
            )
        except Exception:
            pass
        return False
    except Seedance25RequestRejectedError as exc:
        if known_task_id:
            raise Seedance25TaskPendingError(
                f"Seedance 2.5 existing task was rejected during status lookup; keep recovery open: {exc}"
            ) from exc
        await _refund_once("provider_request_rejected", exc)
        try:
            await _tg_send_message(
                chat_id,
                f"❌ KIE отклонил запрос Seedance 2.5 до создания задачи. Токены возвращены.\\n{str(exc)[:700]}",
            )
        except Exception:
            pass
        return False
    except Exception as exc:
        if known_task_id:
            raise Seedance25TaskPendingError(
                f"Seedance 2.5 result delivery/poll needs retry for taskId={known_task_id}: {exc}"
            ) from exc
        if provider_submission_started:
            try:
                await _tg_send_message(
                    chat_id,
                    "⚠️ Seedance 2.5: не удалось подтвердить ответ KIE при запуске. "
                    "Повторно не запускай генерацию: списание сохранено для проверки. "
                    f"Код обращения: {charge_ref_id[-8:] or str(job.get('job_id') or '')[-8:]}",
                )
            except Exception:
                pass
            raise Seedance25SubmissionUnknownError(
                f"Seedance 2.5 createTask outcome unknown for job={job.get('job_id')}: {exc}"
            ) from exc
        await _refund_once("before_provider_submit", exc)
        try:
            await _tg_send_message(chat_id, f"❌ Ошибка Seedance 2.5: {str(exc)[:700]}\\nТокены возвращены.")
        except Exception:
            pass
        return False



async def process_tg_veo_relax_video_job(
    job: Dict[str, Any],
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
    on_provider_usage: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> bool:
    """Process Telegram Veo with taskId recovery and charge-verified refunds."""
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    job_id = str(job.get("job_id") or "").strip()
    mode_raw = str(job.get("mode") or "text_to_video").strip().lower()
    mode = "image_to_video" if mode_raw in {"image", "image_to_video", "i2v", "image2video"} else "text_to_video"
    prompt = str(job.get("prompt") or "")
    duration = normalize_veo31_fast_relax_duration(job.get("duration") or 8)
    resolution = normalize_veo31_fast_relax_resolution(job.get("resolution") or "1080p")
    aspect_ratio = normalize_veo31_fast_relax_aspect_ratio(job.get("aspect_ratio") or "16:9")
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "veo31_fast_relax_video_refund").strip()
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
    if not chat_id or not user_id or not job_id:
        raise RuntimeError("tg_veo_relax_video_run job missing chat_id/user_id/job_id")
    if refund_reason != "veo31_fast_relax_video_refund":
        raise RuntimeError("Veo job has an invalid refund reason")
    if charge_tokens <= 0 or not charge_ref_id:
        raise RuntimeError("Veo job missing original charge details")

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("KIE Veo returned an empty taskId")
        if on_provider_task_id is None:
            raise RuntimeError("Veo reliable worker has no taskId persistence callback")
        result = on_provider_task_id(task)
        if hasattr(result, "__await__"):
            await result
        known_task_id = task

    async def _refund_once(stage: str, error: BaseException) -> None:
        original_exists = await asyncio.to_thread(
            ledger_ref_exists, reason="veo31_fast_relax_video", ref_id=charge_ref_id
        )
        if not original_exists:
            raise RuntimeError("Veo refund cannot verify original charge")
        already_refunded = await asyncio.to_thread(
            ledger_ref_exists, reason=refund_reason, ref_id=charge_ref_id
        )
        if already_refunded:
            return
        await asyncio.to_thread(
            add_tokens, user_id, charge_tokens, reason=refund_reason, ref_id=charge_ref_id,
            meta={"origin": "tg_veo31_fast_relax_video", "stage": stage, "error": str(error)[:300]},
        )

    frame_urls = []
    start_url = str(job.get("start_frame_url") or "").strip()
    last_url = str(job.get("last_frame_url") or "").strip()
    try:
        if mode == "image_to_video":
            if not start_url:
                raise Veo31FastRelaxError("Для Veo 3.1 Fast Relax Image → Video нужен первый кадр")
            frame_urls.append(start_url)
            if last_url:
                frame_urls.append(last_url)
        video_url = await run_veo31_fast_relax(
            user_id=user_id, prompt=prompt, mode=mode, duration=duration,
            resolution=resolution, aspect_ratio=aspect_ratio, image_urls=frame_urls,
            on_task_id=_persist_task_id, on_provider_usage=on_provider_usage,
            resume_task_id=known_task_id,
        )
        if not video_url:
            raise Veo31FastRelaxPendingError("Veo task has no video URL yet")
        await _tg_send_video_url(chat_id, video_url, caption="✅ Veo 3.1 Fast Relax готов")
        return True
    except Veo31FastRelaxPendingError:
        raise
    except Veo31FastRelaxTaskFailedError as exc:
        await _refund_once("provider_terminal_fail", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка Veo 3.1 Fast Relax: {exc}")
        return False
    except Veo31FastRelaxError as exc:
        if known_task_id:
            raise Veo31FastRelaxPendingError(f"Veo task requires recovery without refund: {exc}") from exc
        await _refund_once("provider_rejected_or_invalid", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка Veo 3.1 Fast Relax: {exc}")
        return False
    except Exception as exc:
        if known_task_id:
            raise Veo31FastRelaxPendingError(f"Veo task requires retry without refund: {exc}") from exc
        raise

async def process_tg_kling3_kie_video_job(
    job: Dict[str, Any],
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
    before_provider_submit: Optional[Callable[[], Any]] = None,
) -> bool:
    """Process Telegram Kling 3.0 - New with durable taskId-based recovery."""
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    job_id = str(job.get("job_id") or "").strip()
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "kling3_kie_refund").strip()
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
    if not chat_id or not user_id or not job_id:
        raise RuntimeError("tg_kling3_kie_run job missing chat_id/user_id/job_id")
    if refund_reason != "kling3_kie_refund":
        raise RuntimeError("Kling 3.0 - New job has an invalid refund reason")
    if charge_tokens <= 0 or not charge_ref_id:
        raise RuntimeError("Kling 3.0 - New job missing original charge details")

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("KIE Kling 3.0 returned an empty taskId")
        if on_provider_task_id is None:
            raise RuntimeError("Kling 3.0 reliable worker has no taskId persistence callback")
        result = on_provider_task_id(task)
        if hasattr(result, "__await__"):
            await result
        known_task_id = task

    async def _refund_once(stage: str, error: BaseException) -> None:
        original_exists = await asyncio.to_thread(
            ledger_ref_exists, reason="kling3_kie_create", ref_id=charge_ref_id
        )
        if not original_exists:
            raise RuntimeError("Kling 3.0 refund cannot verify original charge")
        refunded = await asyncio.to_thread(
            refund_wan3_once,
            user_id,
            charge_tokens,
            reason=refund_reason,
            ref_id=charge_ref_id,
            meta={"origin": "tg_kling3_kie", "stage": stage, "error": str(error)[:300]},
        )
        if not refunded:
            already_refunded = await asyncio.to_thread(
                ledger_ref_exists, reason=refund_reason, ref_id=charge_ref_id
            )
            if not already_refunded:
                raise RuntimeError("Kling 3.0 atomic refund was not confirmed")

    try:
        if not known_task_id:
            if before_provider_submit is None:
                raise RuntimeError("Kling reliable worker has no durable pre-submit marker callback")
            marker_result = before_provider_submit()
            if hasattr(marker_result, "__await__"):
                await marker_result
            try:
                created = await create_kling3_kie_task(
                    prompt=str(job.get("prompt") or ""),
                    duration=int(job.get("duration") or 5),
                    mode=str(job.get("kie_mode") or "pro"),
                    enable_audio=bool(job.get("enable_audio")),
                    aspect_ratio=str(job.get("aspect_ratio") or "16:9"),
                    generation_mode=str(job.get("mode") or "text_to_video"),
                    start_image_url=str(job.get("start_image_url") or "").strip() or None,
                    end_image_url=str(job.get("end_image_url") or "").strip() or None,
                    multi_shots=list(job.get("multi_shots") or []),
                    kling_elements=list(job.get("kling_elements") or []),
                    request_id=job_id,
                )
            except Kling3KieSubmissionUnknownError:
                raise
            except Kling3KieError as exc:
                await _refund_once("provider_rejected_create", exc)
                await _tg_send_message(chat_id, f"❌ Kling 3.0 - New: {exc}")
                return False
            known_task_id = extract_kling3_kie_task_id(created)
            if not known_task_id:
                raise Kling3KieSubmissionUnknownError(
                    f"Kling 3.0 - New create response has no taskId for job={job_id}"
                )
            await _persist_task_id(known_task_id)

        while True:
            result = await get_kling3_kie_task(known_task_id)
            normalized = normalize_kling3_kie_task(result)
            status = str(normalized.get("status") or "").strip().lower()
            if status == "failed":
                error = Kling3KieError(
                    normalized.get("error_message") or
                    f"Kling 3.0 - New terminal provider status: {normalized.get('provider_status')}"
                )
                await _refund_once("provider_terminal_fail", error)
                await _tg_send_message(chat_id, f"❌ Kling 3.0 - New: {error}")
                return False
            video_url = str(normalized.get("video_url") or normalized.get("output_url") or "").strip()
            if video_url and normalized.get("finished"):
                await _tg_send_video_url(chat_id, video_url, caption="✅ Kling 3.0 - New готов")
                return True
            await asyncio.sleep(5.0)
    except Kling3KieSubmissionUnknownError as exc:
        try:
            await _tg_send_message(
                chat_id,
                "⚠️ Kling 3.0 - New: KIE не подтвердил результат запуска. "
                "Не запускай генерацию повторно: списание сохранено для проверки. "
                f"Код обращения: {charge_ref_id[-8:]}",
            )
        except Exception:
            pass
        raise
    except Exception as exc:
        if known_task_id:
            raise RuntimeError(
                f"Kling 3.0 - New task requires retry without refund; taskId={known_task_id}: {exc}"
            ) from exc
        raise


async def process_tg_kling3_turbo_video_job(
    job: Dict[str, Any],
    on_provider_task_id: Optional[Callable[[str], Any]] = None,
    before_provider_submit: Optional[Callable[[], Any]] = None,
) -> bool:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    mode = normalize_kling3_turbo_mode(job.get("mode") or "text_to_video")
    prompt = str(job.get("prompt") or "")
    duration = normalize_kling3_turbo_duration(job.get("duration") or 5)
    resolution = normalize_kling3_turbo_resolution(job.get("resolution") or "720p")
    aspect_ratio = normalize_kling3_turbo_aspect_ratio(job.get("aspect_ratio") or "16:9")
    start_frame_url = str(job.get("start_frame_url") or "").strip()
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "kling3_turbo_refund").strip()
    job_id = str(job.get("job_id") or "").strip()
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()

    if not chat_id or not user_id or not job_id:
        raise RuntimeError("tg_kling3_turbo_video_run job missing chat_id/user_id/job_id")
    if refund_reason != "kling3_turbo_refund":
        raise RuntimeError("Kling 3.0 Turbo job has an invalid refund reason")
    if charge_tokens <= 0 or not charge_ref_id:
        raise RuntimeError("Kling 3.0 Turbo job missing original charge details")

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("Kling 3.0 Turbo returned an empty taskId")
        if on_provider_task_id is None:
            raise RuntimeError("Kling 3.0 Turbo reliable worker has no taskId persistence callback")
        maybe = on_provider_task_id(task)
        if hasattr(maybe, "__await__"):
            await maybe
        known_task_id = task

    async def _refund_once(stage: str, error: BaseException) -> None:
        # Atomic RPC validates the exact Kling Turbo source debit and serializes
        # concurrent retries. Never emulate this with ledger_ref_exists + add_tokens.
        original_exists = await asyncio.to_thread(
            ledger_ref_exists, reason="kling3_turbo_create", ref_id=charge_ref_id
        )
        if not original_exists:
            raise RuntimeError("Kling 3.0 Turbo refund cannot verify original charge")
        await asyncio.to_thread(
            refund_wan3_once,
            user_id,
            charge_tokens,
            reason=refund_reason,
            ref_id=charge_ref_id,
            meta={"origin": "tg_kling3_turbo_video", "stage": stage, "error": str(error)[:300]},
        )
        confirmed_refund = await asyncio.to_thread(
            ledger_ref_exists, reason=refund_reason, ref_id=charge_ref_id
        )
        if not confirmed_refund:
            raise RuntimeError("Kling Turbo atomic refund ledger row was not confirmed")
        reconciled = await asyncio.to_thread(
            mark_wan3_refund_reconciled,
            charge_ref_id,
            stage="kling3_turbo_atomic_refund_confirmed",
            charge_reason="kling3_turbo_create",
        )
        if not reconciled:
            raise RuntimeError("Kling Turbo recovery ledger row could not be closed")

    try:
        if mode == "image_to_video" and not start_frame_url:
            raise Kling3TurboKieError("Для Kling 3.0 Turbo Image → Video нужен start frame")
        if not known_task_id:
            if before_provider_submit is None:
                raise RuntimeError("Kling Turbo reliable worker has no durable pre-submit marker callback")
            marker_result = before_provider_submit()
            if hasattr(marker_result, "__await__"):
                await marker_result
        _task_id, _raw_task, video_url = await run_kling3_turbo_task_and_wait(
            prompt=prompt,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            mode=mode,
            image_url=start_frame_url if mode == "image_to_video" else None,
            request_id=job_id,
            resume_task_id=known_task_id,
            on_task_id=_persist_task_id,
        )
        if not video_url:
            raise Kling3TurboTaskPendingError(
                "Kling 3.0 Turbo task has no video URL yet", task_id=known_task_id
            )
        await _tg_send_video_url(chat_id, video_url, caption="✅ Kling 3.0 Turbo готов")
        return True
    except Kling3TurboSubmissionUnknownError as exc:
        try:
            await _tg_send_message(
                chat_id,
                "⚠️ Kling 3.0 Turbo: KIE не подтвердил результат запуска. "
                "Не запускай генерацию повторно: списание сохранено для проверки. "
                f"Код обращения: {charge_ref_id[-8:]}",
            )
        except Exception:
            pass
        raise
    except Kling3TurboTaskPendingError:
        raise
    except Kling3TurboTaskFailedError as exc:
        await _refund_once("provider_terminal_fail", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка Kling 3.0 Turbo: {exc}")
        return False
    except Kling3TurboKieError as exc:
        if known_task_id:
            raise Kling3TurboTaskPendingError(
                f"Kling 3.0 Turbo task requires retry without refund: {exc}",
                task_id=known_task_id,
            ) from exc
        await _refund_once("provider_rejected_create", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка Kling 3.0 Turbo: {exc}")
        return False
    except Exception as exc:
        if known_task_id:
            raise Kling3TurboTaskPendingError(
                f"Kling 3.0 Turbo task requires retry without refund: {exc}",
                task_id=known_task_id,
            ) from exc
        raise




async def process_tg_grok_video_job(job: Dict[str, Any], on_provider_task_id: Optional[Callable[[str], Any]] = None) -> bool:
    """Process Telegram Grok with durable taskId recovery and refund safety."""
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    job_id = str(job.get("job_id") or "").strip()
    model = normalize_grok_model(job.get("model") or GROK_LEGACY_MODEL)
    mode = str(job.get("mode") or "text_to_video").strip().lower()
    prompt = str(job.get("prompt") or "")
    if is_grok15_model(model):
        duration = normalize_grok15_duration(job.get("duration") or 5)
        resolution = normalize_grok15_resolution(job.get("resolution") or "480p")
        aspect_ratio = normalize_grok15_aspect_ratio(job.get("aspect_ratio") or "16:9")
        provider_mode, display_name = "", "Grok 1.5 Preview"
    else:
        duration = normalize_grok_duration(job.get("duration") or 6)
        resolution = normalize_grok_resolution(job.get("resolution") or "480p")
        aspect_ratio = normalize_grok_aspect_ratio(job.get("aspect_ratio") or "16:9")
        provider_mode = normalize_grok_provider_mode(job.get("provider_mode") or "normal")
        display_name = "Grok"
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    refund_reason = str(job.get("refund_reason") or "grok_video_refund").strip()
    known_task_id = str(job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
    if not chat_id or not user_id or not job_id:
        raise RuntimeError("tg_grok_video_run job missing chat_id/user_id/job_id")
    if refund_reason != "grok_video_refund" or charge_tokens <= 0 or not charge_ref_id:
        raise RuntimeError("Grok job has invalid refund or original charge details")

    async def _persist_task_id(task_id: str) -> None:
        nonlocal known_task_id
        task = str(task_id or "").strip()
        if not task:
            raise RuntimeError("KIE Grok returned an empty taskId")
        if on_provider_task_id is not None:
            result = on_provider_task_id(task)
            if hasattr(result, "__await__"):
                await result
        known_task_id = task

    async def _refund_once(stage: str, error: BaseException) -> None:
        original_exists = await asyncio.to_thread(ledger_ref_exists, reason="grok_video", ref_id=charge_ref_id)
        if not original_exists:
            raise RuntimeError("Grok refund cannot verify original charge")
        if await asyncio.to_thread(ledger_ref_exists, reason=refund_reason, ref_id=charge_ref_id):
            return
        await asyncio.to_thread(
            add_tokens, user_id, charge_tokens, reason=refund_reason, ref_id=charge_ref_id,
            meta={"origin": "tg_grok_video", "model": model, "stage": stage, "error": str(error)[:300]},
        )

    start_frame_url = str(job.get("start_frame_url") or "").strip()
    try:
        if mode == "image_to_video" and not start_frame_url:
            raise GrokVideoError(f"Для {display_name} Image → Video нужен start frame")
        common = {"on_task_id": _persist_task_id, "resume_task_id": known_task_id}
        if is_grok15_model(model):
            if mode != "image_to_video":
                raise GrokVideoError("Grok 1.5 Preview поддерживает только Image → Video")
            video_url = await run_grok15_image_to_video(
                user_id=user_id, image_url=start_frame_url, prompt=prompt, duration=duration,
                resolution=resolution, aspect_ratio=aspect_ratio, **common,
            )
        elif mode == "image_to_video":
            video_url = await run_grok_image_to_video(
                user_id=user_id, image_url=start_frame_url, prompt=prompt, duration=duration,
                resolution=resolution, aspect_ratio=aspect_ratio, provider_mode=provider_mode, **common,
            )
        else:
            video_url = await run_grok_text_to_video(
                prompt=prompt, duration=duration, resolution=resolution,
                aspect_ratio=aspect_ratio, provider_mode=provider_mode, **common,
            )
        if not video_url:
            raise GrokTaskPendingError("Grok task has no video URL yet")
        await _tg_send_video_url(chat_id, video_url, caption=f"✅ {display_name} готов")
        return True
    except GrokTaskPendingError as exc:
        if on_provider_task_id is None:
            try:
                await _tg_send_message(
                    chat_id,
                    "⚠️ Grok: результат KIE пока не подтверждён. Автоматический возврат не выполнен, "
                    "повторный запуск не выполняй. Нужна проверка задания. Код: " + charge_ref_id[-8:],
                )
            except Exception:
                pass
            return False
        raise
    except GrokTaskFailedError as exc:
        await _refund_once("provider_terminal_fail", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка {display_name}: {exc}")
        return False
    except GrokVideoError as exc:
        if known_task_id:
            raise GrokTaskPendingError(f"Grok task requires retry without refund: {exc}") from exc
        await _refund_once("provider_rejected_or_invalid", exc)
        await _tg_send_message(chat_id, f"❌ Ошибка {display_name}: {exc}")
        return False
    except Exception as exc:
        if known_task_id:
            raise GrokTaskPendingError(f"Grok task requires retry without refund: {exc}") from exc
        raise


async def process_tg_omni_flash_video_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    mode = normalize_gemini_omni_mode(job.get("mode") or "text_to_video")
    prompt = str(job.get("prompt") or "")
    duration = normalize_gemini_omni_duration(job.get("duration") or 8)
    resolution = normalize_gemini_omni_resolution(job.get("resolution") or "1080p")
    aspect_ratio = normalize_gemini_omni_aspect_ratio(job.get("aspect_ratio") or "16:9")
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "")
    refund_reason = str(job.get("refund_reason") or "gemini_omni_video_refund")

    if not chat_id or not user_id:
        raise RuntimeError("tg_omni_flash_video_run job missing chat_id/user_id")

    try:
        refs = [str(url or "").strip() for url in (job.get("reference_image_urls") or []) if str(url or "").strip()]
        source_video_url = ""
        source_video_end = None

        if mode == "video_edit":
            source_video_upload_id = str(job.get("source_video_upload_id") or "").strip()
            source_duration = 0.0

            if source_video_upload_id:
                upload_row = get_workspace_upload_row(user_id, source_video_upload_id)
                if not upload_row:
                    raise GeminiOmniVideoError("Исходное видео Google Omni Flash не найдено в workspace uploads")
                if str(upload_row.get("file_type") or "").strip().lower() != "video":
                    raise GeminiOmniVideoError("Исходный файл Google Omni Flash не является видео")

                source_duration = float(upload_row.get("duration_sec") or 0.0)
                access = build_workspace_video_access_urls(
                    storage_path=str(upload_row.get("storage_path") or "").strip(),
                    fallback_url=str(upload_row.get("download_url") or upload_row.get("video_url") or upload_row.get("signed_url") or "").strip() or None,
                    expires_in=3600,
                )
                source_video_url = str(access.get("download_url") or access.get("video_url") or "").strip()
            else:
                # Backward compatibility for already queued v3 jobs. New Telegram jobs must pass source_video_upload_id.
                source_video_url = str(job.get("source_video_url") or "").strip()

            if not source_video_url:
                raise GeminiOmniVideoError("Для Google Omni Flash Video Edit нужно исходное видео")

            end_seed = job.get("source_video_end") or source_duration or KIE_OMNI_VIDEO_EDIT_MAX_DURATION_SEC
            try:
                source_video_end = int(max(1, min(float(KIE_OMNI_VIDEO_EDIT_MAX_DURATION_SEC), float(end_seed))))
            except Exception:
                source_video_end = int(KIE_OMNI_VIDEO_EDIT_MAX_DURATION_SEC)

        if mode == "image_to_video" and not refs:
            raise GeminiOmniVideoError("Для Google Omni Flash нужен хотя бы один reference image")
        if mode == "video_edit" and len(refs) > 5:
            raise GeminiOmniVideoError("Для Google Omni Flash Video Edit доступно максимум 5 фото-референсов")
        video_url = await run_gemini_omni_video(
            user_id=user_id,
            prompt=prompt,
            duration=duration,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            reference_image_urls=refs if mode in {"image_to_video", "video_edit"} else None,
            source_video_url=source_video_url if mode == "video_edit" else None,
            source_video_start=0,
            source_video_end=source_video_end if mode == "video_edit" else None,
        )
        if not video_url:
            raise GeminiOmniVideoError("Google Omni Flash did not return video url")
        if resolution == "4k":
            await _tg_send_message(chat_id, f"✅ Google Omni Flash готов:\n{video_url}")
        else:
            await _tg_send_video_url(chat_id, video_url, caption="✅ Google Omni Flash готов")
    except Exception as e:
        if charge_tokens > 0:
            try:
                add_tokens(
                    int(user_id),
                    int(charge_tokens),
                    reason=refund_reason,
                    ref_id=charge_ref_id or None,
                    meta={"origin": "tg_omni_flash_video", "error": str(e)[:300]},
                )
            except TypeError:
                add_tokens(int(user_id), int(charge_tokens), reason=refund_reason)
            except Exception:
                pass
        try:
            await _tg_send_message(chat_id, f"❌ Ошибка Google Omni Flash: {e}")
        except Exception:
            pass


async def process_tg_tts_job(job: Dict[str, Any]) -> None:
    chat_id = int(job.get("chat_id") or 0)
    user_id = int(job.get("user_id") or 0)
    user_text = str(job.get("text") or "").strip()
    voice_id = str(job.get("voice_id") or "").strip()
    voice_name = str(job.get("voice_name") or "голос").strip() or "голос"
    model_id = str(job.get("model_id") or "eleven_multilingual_v2").strip() or "eleven_multilingual_v2"
    main_menu_reply_markup = job.get("main_menu_reply_markup") if isinstance(job.get("main_menu_reply_markup"), dict) else None
    help_menu_reply_markup = job.get("help_menu_reply_markup") if isinstance(job.get("help_menu_reply_markup"), dict) else main_menu_reply_markup
    free_tts_consumed = bool(job.get("free_tts_consumed"))

    if not chat_id or not user_id:
        raise RuntimeError("tg_tts_run job missing chat_id/user_id")
    if not user_text:
        raise RuntimeError("tg_tts_run job missing text")
    if not voice_id:
        raise RuntimeError("tg_tts_run job missing voice_id")

    try:
        await _tg_send_message(chat_id, f"🔊 Озвучиваю ({voice_name})…")
        tts = ww._get_tts()
        audio_bytes = await tts.tts(
            text=user_text,
            voice_id=voice_id,
            model_id=model_id,
            output_format="mp3_44100_128",
            language_code=None,
            voice_settings={
                "stability": 0.5,
                "similarity_boost": 0.75,
            },
        )
        await _tg_send_audio_bytes(
            chat_id,
            audio_bytes,
            filename="tts.mp3",
            caption=f"✅ Озвучка — {voice_name}",
            reply_markup=main_menu_reply_markup,
        )
    except Exception as e:
        if free_tts_consumed:
            try:
                release_free_usage(user_id, FEATURE_TTS)
            except Exception as release_err:
                print(f"[workspace_media] tg_tts release_free_usage failed job={job.get('job_id')}: {release_err}", flush=True)
        try:
            await _tg_send_message(
                chat_id,
                f"❌ Не получилось озвучить: {str(e)[:800]}",
                reply_markup=help_menu_reply_markup,
            )
        except Exception:
            pass


async def process_workspace_music_job(
    job: Dict[str, Any],
    *,
    on_provider_task_id: Optional[Callable[[str, str], Any]] = None,
    resume_task_id: str = "",
    resume_backend: str = "",
) -> bool:
    generation_id = str(job.get("generation_id") or "").strip()
    user_id = int(job.get("user_id") or 0)
    payload = ww.MusicGenerateIn(**dict(job.get("payload") or {}))
    return bool(await ww._run_workspace_music_job(
        generation_id=generation_id,
        user_id=user_id,
        payload=payload,
        charge_tokens=int(job.get("charge_tokens") or 0),
        charge_ref_id=str(job.get("charge_ref_id") or ""),
        resume_task_id=str(resume_task_id or ""),
        resume_backend=str(resume_backend or ""),
        on_provider_task_id=on_provider_task_id,
    ))


async def process_workspace_tts_job(job: Dict[str, Any]) -> None:
    generation_id = str(job.get("generation_id") or "").strip()
    user_id = int(job.get("user_id") or 0)
    payload = ww.TTSGenerateIn(**dict(job.get("payload") or {}))
    if not generation_id or not user_id:
        raise RuntimeError("workspace_tts_run job missing generation_id/user_id")

    try:
        ww._update_workspace_voice_generation(
            generation_id,
            {
                "status": "processing",
                "error_message": None,
                "error_code": None,
                "updated_at": ww._utc_now_iso(),
            },
        )
        language_code = ww._workspace_tts_language_code(payload.language_code)
        voice_settings = ww._workspace_tts_voice_settings(payload)
        tts = ww._get_tts()
        audio_bytes = await tts.tts(
            text=payload.text,
            voice_id=payload.voice_id,
            model_id=payload.model_id,
            output_format=payload.output_format,
            language_code=language_code,
            voice_settings=voice_settings,
        )
        ext = ww._workspace_voice_ext(payload.output_format)
        mime_type = ww._workspace_voice_content_type(payload.output_format)
        output_path = ww._workspace_voice_output_path(user_id, ext)
        audio_url = ww.upload_bytes_to_supabase(output_path, audio_bytes, mime_type)
        done_iso = ww._utc_now_iso()
        ww._update_workspace_voice_generation(
            generation_id,
            {
                "status": "completed",
                "storage_path": output_path,
                "audio_url": audio_url,
                "download_url": audio_url,
                "file_size_bytes": len(audio_bytes or b""),
                "mime_type": mime_type,
                "error_code": None,
                "error_message": None,
                "updated_at": done_iso,
                "completed_at": done_iso,
            },
        )
    except Exception as e:
        if job.get("free_tts_consumed") is True:
            release_free_usage(user_id, FEATURE_TTS)
        ww._mark_workspace_voice_generation_failed(generation_id, str(e), error_code="provider_error")


async def _wait_for_midjourney_job(job_id: str, *, poll_interval_sec: float = 3.0, timeout_sec: float = 900.0) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()
    started = loop.time()
    while True:
        payload = await get_midjourney_job(job_id)
        status = str(payload.get("status") or "").strip().lower()
        if status in {"completed", "failed"}:
            return payload
        if (loop.time() - started) >= timeout_sec:
            raise LegnextMidjourneyError(f"Midjourney polling timeout for job {job_id}")
        await asyncio.sleep(poll_interval_sec)


async def _process_midjourney_workspace_image_job(job: Dict[str, Any]) -> Dict[str, Any]:
    action = str(job.get("mj_action") or "generate").strip().lower() or "generate"
    run_prompt = str(job.get("run_prompt") or "").strip()
    source_task_id = str(job.get("source_task_id") or "").strip()
    variation_type_name = str(job.get("variation_type") or "subtle").strip().lower()
    selected_image_no = job.get("selected_image_no")

    if action == "generate":
        created = await create_midjourney_diffusion(text=run_prompt)
    elif action == "reroll":
        if not source_task_id:
            raise LegnextMidjourneyError("Midjourney reroll requires source_task_id")
        created = await create_midjourney_reroll(job_id=source_task_id)
    elif action == "variation":
        if not source_task_id:
            raise LegnextMidjourneyError("Midjourney variation requires source_task_id")
        if selected_image_no is None:
            raise LegnextMidjourneyError("Midjourney variation requires selected_image_no")
        variation_type = 1 if variation_type_name == "strong" else 0
        created = await create_midjourney_variation(
            job_id=source_task_id,
            image_no=int(selected_image_no),
            variation_type=variation_type,
        )
    else:
        raise LegnextMidjourneyError(f"Unsupported Midjourney action: {action}")

    provider_task_id = str(created.get("job_id") or "").strip()
    if not provider_task_id:
        raise LegnextMidjourneyError("Midjourney API did not return job_id")

    final_payload = await _wait_for_midjourney_job(provider_task_id)
    status = str(final_payload.get("status") or "").strip().lower()
    if status != "completed":
        error = final_payload.get("error") or {}
        message = str(error.get("message") or error.get("raw_message") or final_payload.get("detail") or f"Midjourney task finished with status {status}")
        raise LegnextMidjourneyError(message)

    return {
        "provider_task_id": provider_task_id,
        "final_payload": final_payload,
    }



def _image26_generation_row(generation_id, user_id):
    if ww.supabase is None or not generation_id:
        raise RuntimeError("Image26 generation storage unavailable")
    response = (
        ww.supabase.table(ww._WORKSPACE_IMAGE_GENERATIONS_TABLE)
        .select("id,status,image_url")
        .eq("id", str(generation_id))
        .eq("user_id", str(user_id))
        .limit(1)
        .execute()
    )
    rows = getattr(response, "data", None) or []
    if not rows:
        raise RuntimeError("Image26 generation row unavailable")
    return rows[0]


TOPAZ_SUBMISSION_MARKER = "topaz_provider_submission_started"


def _topaz_generation_row(generation_id, user_id):
    """Read the existing Workspace row used as the durable Topaz task receipt."""
    if ww.supabase is None or not generation_id:
        raise RuntimeError("Topaz generation storage unavailable")
    response = (
        ww.supabase.table(ww._WORKSPACE_IMAGE_GENERATIONS_TABLE)
        .select("id,status,image_url,provider_task_id,error_code,source_image_url,preset_slug,model,mode,prompt,resolution,aspect_ratio")
        .eq("id", str(generation_id))
        .eq("user_id", str(user_id))
        .limit(1)
        .execute()
    )
    rows = getattr(response, "data", None) or []
    if not rows:
        raise RuntimeError("Topaz generation row unavailable")
    return rows[0]


async def settle_image26_failure(job):
    return await _settle_reliable_image_failure(job, {"gpt_image_26_flare_refund", "gpt_image_26_sunburst_refund"})


async def settle_nb3_failure(job):
    if job.get("provider") != "nano_banana_3":
        raise RuntimeError("Invalid Nano Banana 3 refund provider")
    return await _settle_reliable_image_failure(job, {"nano_banana_3_refund"})


async def _settle_reliable_image_failure(job, allowed_reasons):
    """Refund only a confirmed terminal KIE failure, verifying the original charge."""
    from billing_db import resolve_billing_user_id, supabase
    from seedance25_billing import refund_seedance25_once
    import uuid

    def settle():
        generation_id = str(job["generation_id"])
        user_id = int(job["user_id"])
        row = _image26_generation_row(generation_id, user_id)
        if row.get("status") == "completed" or row.get("image_url"):
            raise RuntimeError("Refusing refund of completed image")
        amount = int(job.get("charge_tokens") or 0)
        if amount < 0:
            raise RuntimeError("Invalid refund amount")
        if amount:
            if supabase is None:
                raise RuntimeError("Billing database unavailable for Image26 refund")
            reason = str(job.get("refund_reason") or "")
            if reason not in allowed_reasons:
                raise RuntimeError("Invalid Image26 refund reason")
            ref = str(uuid.UUID(str(job["charge_ref_id"])))
            uid = int(resolve_billing_user_id(user_id))

            def ledger_rows(ledger_reason):
                return (
                    supabase.table("bot_balance_ledger")
                    .select("delta_tokens,meta")
                    .eq("telegram_user_id", uid)
                    .eq("reason", ledger_reason)
                    .eq("ref_id", ref)
                    .limit(2)
                    .execute()
                    .data or []
                )

            charges = ledger_rows(reason.removesuffix("_refund"))
            if len(charges) != 1 or int(charges[0]["delta_tokens"]) != -amount:
                raise RuntimeError("Image26 charge not verified")
            existing = ledger_rows(reason)
            refund_meta = {"origin": "workspace_image", "generation_id": generation_id, "stage": "confirmed_provider_failure"}
            if reason == "nano_banana_3_refund":
                billing_uid = int(resolve_billing_user_id(user_id))
                if billing_uid != int(job.get("billing_user_id") or 0):
                    raise RuntimeError("Nano Banana 3 billing identity changed; refusing refund")
                if ref != generation_id or amount <= 0:
                    raise RuntimeError("Nano Banana 3 charge reference or amount is invalid")
                charge = NB3Charge(
                    billing_uid,
                    ref,
                    amount,
                    str(job.get("charge_fingerprint") or ""),
                    str(job.get("model") or "nano-banana-3"),
                    str(job.get("resolution") or "1K").upper(),
                )
                refund_nb3_once(supabase, charge, meta=refund_meta)
                existing = ledger_rows(reason)
                if (
                    len(existing) != 1
                    or int(existing[0]["delta_tokens"]) != amount
                    or not isinstance(existing[0].get("meta"), dict)
                    or existing[0]["meta"].get("request_fingerprint") != charge.fingerprint
                ):
                    raise RuntimeError("Nano Banana 3 refund not verified")
            else:
                if not existing:
                    refund_seedance25_once(
                        user_id,
                        amount,
                        reason=reason,
                        ref_id=ref,
                        meta=refund_meta,
                    )
                    existing = ledger_rows(reason)
                if len(existing) != 1 or int(existing[0]["delta_tokens"]) != amount:
                    raise RuntimeError("Image26 refund not verified")

        ww._update_workspace_image_generation(
            generation_id,
            {"status": "failed", "error_code": "provider_error", "error_message": "Ошибка генерации", "completed_at": ww._utc_now_iso()},
        )
        if _image26_generation_row(generation_id, user_id).get("status") != "failed":
            raise RuntimeError("Image26 failure status not persisted")

    await asyncio.to_thread(settle)


async def process_workspace_image_job(job: Dict[str, Any], on_provider_task_id: Optional[Callable[[str], Any]] = None, before_provider_submit: Optional[Callable[[], Any]] = None, on_provider_task_complete: Optional[Callable[[Dict[str, Any]], Any]] = None) -> None:
    generation_id = str(job.get("generation_id") or "").strip()
    is_trend = job.get("origin") == "trend_marketplace"

    async def _trend_image_task_id(task_id: str) -> None:
        ww._update_workspace_image_generation(generation_id, {"provider_task_id": str(task_id), "status": "processing"})
        if on_provider_task_id is not None:
            maybe = on_provider_task_id(str(task_id))
            if hasattr(maybe, "__await__"):
                await maybe

    trend_provider_options = ({"on_task_id": _trend_image_task_id, "resume_task_id": str(job.get("resume_task_id") or "")} if is_trend else {})
    user_id = int(job.get("user_id") or 0)
    provider = str(job.get("provider") or "").strip().lower()
    model = str(job.get("model") or "").strip()
    mode = str(job.get("mode") or "").strip().lower()
    prompt = str(job.get("prompt") or "")
    run_prompt = str(job.get("run_prompt") or "")
    resolution = str(job.get("resolution") or "2K").strip().upper() or "2K"
    aspect_ratio = str(job.get("aspect_ratio") or "match_input_image").strip() or "match_input_image"
    safety_level = str(job.get("safety_level") or "high").strip().lower() or "high"
    preset_slug = str(job.get("preset_slug") or "standard").strip().lower() or "standard"
    refund_reason = str(job.get("refund_reason") or "workspace_image_refund")
    charge_tokens = int(job.get("charge_tokens") or 0)
    charge_ref_id = str(job.get("charge_ref_id") or "")

    if provider == "nano_banana_3" and (before_provider_submit is None or on_provider_task_id is None):
        raise RuntimeError("Nano Banana 3 requires its reliable queue")

    if provider in {"gpt_image_26", "nano_banana_3"} and before_provider_submit is not None:
        row = await asyncio.to_thread(_image26_generation_row, generation_id, user_id)
        if row.get("status") == "completed" and row.get("image_url"):
            return
        if row.get("status") in {"completed", "failed"}:
            raise RuntimeError("Image26 terminal generation requires reconciliation")

    if provider == "nano_banana_3":
        from billing_db import resolve_billing_user_id, supabase as billing_client
        canonical_uid = await asyncio.to_thread(resolve_billing_user_id, user_id)
        if int(canonical_uid) != int(job.get("billing_user_id") or 0):
            raise RuntimeError("Nano Banana 3 billing identity changed; reconcile first")
        if charge_tokens <= 0 or charge_ref_id != generation_id or not job.get("charge_fingerprint"):
            raise RuntimeError("Nano Banana 3 charge evidence missing")
        nb3_model = str(job.get("model") or "nano-banana-3").strip()
        nb3_resolution = str(job.get("resolution") or "1K").strip().upper()
        await asyncio.to_thread(verify_nb3_charge, billing_client, NB3Charge(
            int(canonical_uid), charge_ref_id, charge_tokens, str(job["charge_fingerprint"]),
            nb3_model, nb3_resolution,
        ))

    source_image_urls = [str(item or "").strip() for item in (job.get("source_image_urls") or []) if str(item or "").strip()]
    source_image = None if (provider in {"nano_banana_2_lite", "nano_banana_pro_new", "gpt_image_2", "gpt_image_26", "nano_banana_3", "gpt_image_2_kie", "seedream_5_pro"} and source_image_urls) else await _download_optional_bytes(job.get("source_image_url"))
    base_image = await _download_optional_bytes(job.get("base_image_url"))

    ww._update_workspace_image_generation(
        generation_id,
        {
            "status": "processing",
            **({"error_code": None, "error_message": None} if provider != "topaz_photo" else {}),
            "updated_at": ww._utc_now_iso(),
        },
    )

    try:
        before_image_url: Optional[str] = None
        after_image_url: Optional[str] = None
        compare_mode = False

        if provider == "midjourney":
            mj_result = await _process_midjourney_workspace_image_job(job)
            final_payload = mj_result["final_payload"]
            output = final_payload.get("output") or {}
            available_actions = output.get("available_actions") or {}
            provider_task_id = str(mj_result.get("provider_task_id") or "").strip()
            image_urls = [str(item or "").strip() for item in (output.get("image_urls") or []) if str(item or "").strip()]
            single_image_url = str(output.get("image_url") or "").strip()
            if not image_urls and single_image_url:
                image_urls = [single_image_url]
            if not image_urls:
                raise LegnextMidjourneyError("Midjourney completed without image URLs")

            uploaded_urls: List[str] = []
            storage_paths: List[str] = []
            total_size = 0
            mime_type = "image/jpeg"
            for remote_url in image_urls:
                out_bytes, ext = await ww._download_workspace_image_bytes(remote_url)
                total_size += len(out_bytes or b"")
                mime_type = ww._workspace_image_content_type(ext)
                output_path = ww._workspace_image_output_path(user_id, ext)
                uploaded_url = ww.upload_bytes_to_supabase(output_path, out_bytes, mime_type)
                uploaded_urls.append(uploaded_url)
                storage_paths.append(output_path)

            image_url = uploaded_urls[0]
            after_image_url = image_url
            now_iso = ww._utc_now_iso()
            ww._update_workspace_image_generation(
                generation_id,
                {
                    "status": "completed",
                    "provider_task_id": provider_task_id,
                    "storage_path": storage_paths[0] if storage_paths else None,
                    "storage_paths_json": storage_paths,
                    "image_url": image_url,
                    "image_urls_json": uploaded_urls,
                    "download_url": image_url,
                    "file_size_bytes": total_size,
                    "mime_type": mime_type,
                    "error_code": None,
                    "error_message": None,
                    "after_image_url": after_image_url,
                    "available_actions_json": available_actions,
                    "updated_at": now_iso,
                    "completed_at": now_iso,
                },
            )
            return

        if provider == "nano_banana":
            out_bytes, ext = await ww.run_nano_banana(source_image, run_prompt, output_format="jpg", aspect_ratio=aspect_ratio)
        elif provider == "nano_banana_2":
            out_bytes, ext = await handle_nano_banana_2(
                source_image,
                run_prompt,
                resolution=resolution,
                output_format="jpg",
                aspect_ratio=aspect_ratio,
                source_image_url=str(job.get("source_image_url") or "").strip() or None,
            )
        elif provider == "seedream":
            from main import ark_edit_image, ark_text_to_image

            seedream_mode = str(job.get("mode") or "").strip().lower()
            if seedream_mode in {"text_to_image", "t2i"}:
                out_bytes = await ark_text_to_image(run_prompt, size=ww._workspace_ark_size(resolution))
            else:
                input_bytes = source_image
                source_filename = job.get("source_filename")
                upload_slot = "seedream_source_worker"
                if seedream_mode in {"image_to_image", "i2i"}:
                    input_bytes = ww._compose_workspace_pair_image(base_image, source_image)
                    aspect_ratio = "match_input_image"
                    source_filename = "seedream_pair.png"
                    upload_slot = "seedream_pair_worker"
                source_url = ww._upload_workspace_input_image(
                    user_id,
                    input_bytes or b"",
                    filename=source_filename,
                    slot=upload_slot,
                )
                out_bytes = await ark_edit_image(
                    source_image_bytes=b"",
                    prompt=run_prompt,
                    size=ww._workspace_ark_size(resolution),
                    source_image_url=source_url,
                )
            ext = ww._workspace_detect_image_ext(out_bytes, default="jpg")
        elif provider == "photosession":
            from main import ark_edit_image

            source_url = ww._upload_workspace_input_image(
                user_id,
                source_image or b"",
                filename=job.get("source_filename"),
                slot="photosession_source_worker",
            )
            out_bytes = await ark_edit_image(
                source_image_bytes=b"",
                prompt=run_prompt,
                size=ww._workspace_ark_size(resolution),
                source_image_url=source_url,
            )
            ext = ww._workspace_detect_image_ext(out_bytes, default="jpg")
        elif provider == "text_to_image":
            from main import ark_text_to_image

            out_bytes = await ark_text_to_image(run_prompt, size=ww._workspace_ark_size(resolution))
            ext = ww._workspace_detect_image_ext(out_bytes, default="jpg")
        elif provider == "gpt_image_2":
            from main import openai_edit_image_v2, openai_generate_image_v2

            size = ww._workspace_gpt_image_2_size(job.get("aspect_ratio"), job.get("mode"))
            gpt_mode = str(job.get("mode") or "").strip().lower()
            if gpt_mode == "image_to_image":
                gpt_source_images = []
                for source_url in source_image_urls[:4]:
                    try:
                        gpt_source_images.append(await _download_bytes(source_url))
                    except Exception:
                        continue
                if not gpt_source_images and source_image:
                    gpt_source_images = [source_image]
                if not gpt_source_images:
                    raise RuntimeError("GPT Image 2.0 Image→Image requires source image")
                out_bytes = await openai_edit_image_v2(gpt_source_images, run_prompt, size=size, mask_png_bytes=None)
            else:
                out_bytes = await openai_generate_image_v2(prompt=run_prompt, size=size)
            ext = ww._workspace_detect_image_ext(out_bytes, default="png")
        elif provider == "gpt_image_26":
            async def _save_gpt_image_26_task_id(task_id: str) -> None:
                if on_provider_task_id is not None:
                    await on_provider_task_id(task_id)
                job["resume_task_id"] = task_id
                ww._update_workspace_image_generation(
                    generation_id,
                    {"provider_task_id": str(task_id), "status": "processing", "updated_at": ww._utc_now_iso()},
                )

            out_bytes, ext = await handle_gpt_image_26_kie(
                run_prompt,
                model=model,
                mode=str(job.get("mode") or "text_to_image"),
                source_image_urls=source_image_urls[:16],
                aspect_ratio=aspect_ratio,
                resolution="1K",
                quality=str(job.get("quality") or "medium"),
                background=str(job.get("background") or "auto"),
                output_format=str(job.get("output_format") or "png"),
                before_submit=before_provider_submit,
                on_task_id=_save_gpt_image_26_task_id,
                resume_task_id=str(job.get("resume_task_id") or ""),
            )
        elif provider == "nano_banana_3":
            async def _save_nb3_task_id(task_id: str) -> None:
                await on_provider_task_id(task_id)
                job["resume_task_id"] = task_id
                ww._update_workspace_image_generation(
                    generation_id,
                    {"provider_task_id": str(task_id), "status": "processing", "updated_at": ww._utc_now_iso()},
                )

            async def _save_nb3_usage(task: Dict[str, Any]) -> None:
                from nano_banana_3_usage import normalize_usage
                usage = normalize_usage(
                    task, expected_task_id=str(job.get("resume_task_id") or ""),
                    resolution=resolution,
                )
                if on_provider_task_complete is not None:
                    result = on_provider_task_complete(usage)
                    if hasattr(result, "__await__"):
                        await result

            out_bytes, ext = await handle_nano_banana_3_kie(
                run_prompt,
                mode=mode,
                source_image_urls=source_image_urls,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                background=str(job.get("background") or "auto"),
                output_format=str(job.get("output_format") or "png"),
                before_submit=before_provider_submit,
                on_task_id=_save_nb3_task_id,
                on_task_complete=_save_nb3_usage,
                resume_task_id=str(job.get("resume_task_id") or ""),
            )
        elif provider == "gpt_image_2_kie":
            gpt_mode = str(job.get("mode") or "text_to_image").strip().lower()
            if gpt_mode == "image_to_image" and not source_image_urls:
                raise RuntimeError("Gpt Image 2 Image→Image requires source image")
            out_bytes, ext = await handle_gpt_image_2_kie(
                run_prompt,
                mode=gpt_mode,
                source_image_urls=source_image_urls[:16],
                resolution=resolution,
                aspect_ratio=aspect_ratio,
                **trend_provider_options,
            )
        elif provider == "seedream_5_pro":
            seedream_mode = str(job.get("mode") or "text_to_image").strip().lower()
            if seedream_mode == "image_to_image" and not source_image_urls:
                raise RuntimeError("Seedream 5.0 Pro Image→Image requires source image")
            out_bytes, ext = await handle_seedream_5_pro_kie(
                run_prompt,
                mode=seedream_mode,
                source_image_urls=source_image_urls[:10],
                resolution=resolution,
                aspect_ratio=aspect_ratio,
                **trend_provider_options,
            )
        elif provider == "topaz_photo":
            topaz_row = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
            preset_slug = str(topaz_row.get("preset_slug") or preset_slug).strip().lower() or "standard"
            preset_settings = ww.get_photo_preset_settings(preset_slug)
            persisted_source_url = str(topaz_row.get("source_image_url") or "").strip()
            source_url = persisted_source_url or str(job.get("source_image_url") or "").strip()
            if not source_url:
                source_url = await ww._upload_workspace_topaz_input_image(
                    user_id,
                    source_image or b"",
                    filename=job.get("source_filename"),
                    slot=f"topaz_{preset_slug}_worker",
                )
                ww._update_workspace_image_generation(generation_id, {"source_image_url": source_url})
                topaz_row = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
                if str(topaz_row.get("source_image_url") or "").strip() != source_url:
                    raise RuntimeError("Topaz source image URL persistence was not confirmed")
            topaz_params = ww.TopazImageParams(
                image_url=source_url,
                enhance_model=str(preset_settings.get("enhance_model") or "Standard V2"),
                upscale_factor=str(preset_settings.get("upscale_factor") or "2x"),
                output_format=str(preset_settings.get("output_format") or "jpg"),
                subject_detection=str(preset_settings.get("subject_detection") or "Foreground"),
                face_enhancement=bool(preset_settings.get("face_enhancement")),
                face_enhancement_creativity=float(preset_settings.get("face_enhancement_creativity") or 0.0),
                face_enhancement_strength=float(preset_settings.get("face_enhancement_strength") or 0.8),
            )
            if topaz_row.get("status") == "completed" and topaz_row.get("image_url"):
                return
            topaz_task_id = str(topaz_row.get("provider_task_id") or "").strip()
            if not topaz_task_id:
                if str(topaz_row.get("error_code") or "").strip():
                    raise RuntimeError(
                        "Topaz prior submission outcome is ambiguous; manual review required, refusing duplicate create"
                    )
                # Persist the pre-submit marker before the paid provider call. If
                # create returns an ambiguous transport error, redelivery cannot
                # submit a second prediction.
                ww._update_workspace_image_generation(
                    generation_id,
                    {"status": "processing", "error_code": TOPAZ_SUBMISSION_MARKER,
                     "error_message": "Проверяется статус отправки задания"},
                )
                topaz_row = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
                if str(topaz_row.get("error_code") or "") != TOPAZ_SUBMISSION_MARKER:
                    raise RuntimeError("Topaz pre-submit marker was not durably confirmed")
                ledger_marked = await asyncio.to_thread(
                    patch_wan3_charge_meta,
                    charge_ref_id,
                    {"topaz_provider_submission_started": True, "topaz_submission_stage": "pre_submit"},
                    charge_reason="workspace_topaz_photo",
                )
                if not ledger_marked:
                    raise RuntimeError("Topaz billing-ledger pre-submit marker was not durably confirmed")

            async def _persist_topaz_task_id(task_id: str) -> None:
                task = str(task_id or "").strip()
                if not task:
                    raise RuntimeError("Topaz returned an empty prediction ID")
                ww._update_workspace_image_generation(
                    generation_id,
                    {"provider_task_id": task, "status": "processing",
                     "error_code": None, "error_message": None, "updated_at": ww._utc_now_iso()},
                )
                saved = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
                if str(saved.get("provider_task_id") or "").strip() != task:
                    raise RuntimeError("Topaz prediction ID persistence was not confirmed")
                ledger_task_saved = await asyncio.to_thread(
                    patch_wan3_charge_meta,
                    charge_ref_id,
                    {"provider_task_id": task, "topaz_provider_submission_started": True,
                     "topaz_submission_stage": "provider_task_id_persisted"},
                    charge_reason="workspace_topaz_photo",
                )
                if not ledger_task_saved:
                    raise RuntimeError("Topaz prediction ID was not durably confirmed in billing ledger")
                if on_provider_task_id is not None:
                    maybe = on_provider_task_id(task)
                    if hasattr(maybe, "__await__"):
                        await maybe

            if topaz_task_id:
                await _persist_topaz_task_id(topaz_task_id)
            topaz_result = await ww._run_workspace_topaz(
                topaz_params,
                prediction_id=topaz_task_id or None,
                on_prediction_id=_persist_topaz_task_id,
            )
            out_bytes, ext = await ww._download_workspace_image_bytes(topaz_result.output_url)
            before_image_url = source_url
            compare_mode = True
        elif provider in {"two_images", "nano_banana_pro"}:
            input_image = source_image
            if provider == "two_images":
                input_image = ww._compose_workspace_pair_image(base_image, source_image)
                aspect_ratio = "match_input_image"
            out_bytes, ext = await ww._workspace_run_nano_banana_pro_site(
                user_id=user_id,
                prompt=run_prompt,
                source_image_bytes=input_image,
                source_filename=job.get("source_filename"),
                resolution=resolution,
                aspect_ratio=aspect_ratio,
                safety_level=safety_level,
            )
        elif provider == "nano_banana_2_lite":
            out_bytes, ext = await ww._workspace_run_nano_banana_2_lite_site(
                user_id=user_id,
                prompt=run_prompt,
                source_image_bytes=source_image,
                source_filename=job.get("source_filename"),
                source_image_urls=source_image_urls,
                aspect_ratio=aspect_ratio,
                require_source_image=(mode == "image_to_image"),
            )
        elif provider == "nano_banana_pro_new":
            out_bytes, ext = await ww._workspace_run_nano_banana_pro_new_site(
                user_id=user_id,
                prompt=run_prompt,
                source_image_bytes=source_image,
                source_filename=job.get("source_filename"),
                source_image_urls=source_image_urls,
                resolution=resolution,
                aspect_ratio=aspect_ratio,
            )
        else:
            raise RuntimeError(f"Unsupported workspace image provider: {provider}")

        output_path = ww._workspace_image_output_path(user_id, ext)
        image_url = ww.upload_bytes_to_supabase(output_path, out_bytes, ww._workspace_image_content_type(ext))
        after_image_url = image_url
        now_iso = ww._utc_now_iso()
        ww._update_workspace_image_generation(
            generation_id,
            {
                "status": "completed",
                "storage_path": output_path,
                "image_url": image_url,
                "download_url": image_url,
                "file_size_bytes": len(out_bytes or b""),
                "mime_type": ww._workspace_image_content_type(ext),
                "error_code": None,
                "error_message": None,
                "preset_slug": preset_slug if provider == "topaz_photo" else None,
                "source_image_url": before_image_url if provider == "topaz_photo" else None,
                "before_image_url": before_image_url if provider == "topaz_photo" else None,
                "after_image_url": after_image_url if provider == "topaz_photo" else image_url,
                "compare_mode": compare_mode if provider == "topaz_photo" else False,
                "updated_at": now_iso,
                "completed_at": now_iso,
            },
        )
        if provider in {"gpt_image_26", "nano_banana_3"} and before_provider_submit is not None:
            row = await asyncio.to_thread(_image26_generation_row, generation_id, user_id)
            if row.get("status") != "completed" or not row.get("image_url"):
                raise RuntimeError("Image26 completion not persisted")
        if provider == "topaz_photo":
            closed = await asyncio.to_thread(
                mark_wan3_refund_reconciled,
                charge_ref_id,
                stage="topaz_workspace_completed",
                charge_reason="workspace_topaz_photo",
            )
            if not closed:
                raise RuntimeError("Topaz completed generation could not close its billing recovery row")
    except Exception as e:
        if is_trend:
            # The combined marketplace operation owns refunds. Keep raw provider
            # errors and private URLs out of buyer-readable history.
            from gpt_image_2_kie import GptImage2TaskFailedError
            from seedream_5_pro_kie import Seedream5ProTaskFailedError
            terminal = isinstance(e, (GptImage2TaskFailedError, Seedream5ProTaskFailedError))
            ww._update_workspace_image_generation(generation_id, {
                "status": "failed" if terminal else "processing",
                "error_code": "provider_error" if terminal else "provider_pending",
                "error_message": "Ошибка генерации" if terminal else "Проверяется статус генерации",
            })
            raise
        if provider == "topaz_photo":
            from topaz_image_replicate import TopazPredictionFailedError
            if isinstance(e, TopazPredictionFailedError):
                failed_row = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
                saved_task_id = str(failed_row.get("provider_task_id") or "").strip()
                if not saved_task_id or saved_task_id != e.prediction_id:
                    raise RuntimeError("Topaz terminal failure does not match the durable Workspace prediction ID") from e
                ww._update_workspace_image_generation(
                    generation_id,
                    {
                        "status": "failed",
                        "error_code": "topaz_provider_terminal_failure",
                        "error_message": "Провайдер подтвердил ошибку генерации",
                        "updated_at": ww._utc_now_iso(),
                        "completed_at": ww._utc_now_iso(),
                    },
                )
                failed_saved = await asyncio.to_thread(_topaz_generation_row, generation_id, user_id)
                if (
                    str(failed_saved.get("status") or "").strip().lower() != "failed"
                    or str(failed_saved.get("error_code") or "").strip() != "topaz_provider_terminal_failure"
                    or str(failed_saved.get("provider_task_id") or "").strip() != e.prediction_id
                ):
                    raise RuntimeError("Topaz terminal failure state was not durably confirmed") from e
                ledger_marked = await asyncio.to_thread(
                    patch_wan3_charge_meta,
                    charge_ref_id,
                    {
                        "topaz_provider_terminal_failure_confirmed": True,
                        "topaz_provider_terminal_status": e.status,
                        "topaz_provider_terminal_failure_at": ww._utc_now_iso(),
                        "topaz_manual_review_required": False,
                        "topaz_recovery_note": None,
                    },
                    charge_reason="workspace_topaz_photo",
                )
                if not ledger_marked:
                    raise RuntimeError("Topaz terminal failure was not confirmed in the source billing ledger") from e
                raise
            # A timeout, transport failure or unknown response is not a terminal
            # provider failure. Preserve the debit and require resume/manual review.
            raise
        if provider in {"gpt_image_26", "nano_banana_3"} and before_provider_submit is not None:
            # The reliable queue owns settlement. Ambiguous failures never refund.
            raise
        if isinstance(e, GPTImage26KIEPendingError):
            ww._update_workspace_image_generation(generation_id, {
                "status": "processing",
                "error_code": "provider_pending",
                "error_message": "Проверяется статус генерации",
                "updated_at": ww._utc_now_iso(),
            })
            raise
        if charge_tokens > 0:
            try:
                try:
                    ww.add_tokens(user_id, charge_tokens, reason=refund_reason, ref_id=charge_ref_id or ww.uuid4().hex, meta={"origin": "workspace_image", "error": str(e)[:300], "generation_id": generation_id})
                except TypeError:
                    ww.add_tokens(user_id, charge_tokens, reason=refund_reason)
            except Exception:
                pass
        ww._mark_workspace_image_generation_failed(generation_id, str(e), error_code="provider_error")
