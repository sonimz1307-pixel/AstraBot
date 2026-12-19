import asyncio
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from billing_db import supabase as billing_supabase
from wan3_billing import (
    get_wan3_charge_meta, list_wan3_recovery_charges, mark_wan3_refund_reconciled,
    patch_wan3_charge_meta, refund_wan3_once, wan3_refund_exists,
)
from wan3_queue_guard import assert_wan3_queue_isolated, wan3_reserved_queues
from kling3_turbo_kie import Kling3TurboSubmissionUnknownError
from wan3_reliable import wan3_reliable_enqueue_known, wan3_release_enqueue_marker
from queue_redis import (
    ack_reliable_job, delete_reliable_job_state, dequeue_job, dequeue_reliable_job, enqueue_job, enqueue_reliable_job,
    get_reliable_job_state, promote_due_delayed_jobs, requeue_reliable_job,
    set_reliable_job_state, touch_reliable_job,
)
from app.services.workspace_worker_jobs import (
    Seedance25SubmissionUnknownError,
    GrokTaskPendingError,
    Veo31FastRelaxPendingError,
    process_tg_seedance25_video_job,
    WorkspaceMusicSubmissionUnknownError,
    process_tg_grok_video_job,
    process_tg_kling3_kie_video_job,
    Kling3KieSubmissionUnknownError,
    process_tg_kling3_turbo_video_job,
    process_tg_omni_flash_video_job,
    process_tg_tts_job,
    process_tg_veo_relax_video_job,
    process_tg_wan3_video_job,
    process_workspace_music_job,
    process_workspace_switchx_ref_job,
    process_workspace_tts_job,
    process_workspace_video_job,
)

WORKSPACE_MEDIA_QUEUE_NAME = (os.getenv("WORKSPACE_MEDIA_QUEUE_NAME", "workspace_media") or "workspace_media").strip() or "workspace_media"
WORKSPACE_VEO_RELAX_QUEUE_NAME = (os.getenv("WORKSPACE_VEO_RELAX_QUEUE_NAME", "workspace_veo_relax") or "workspace_veo_relax").strip() or "workspace_veo_relax"
WORKSPACE_GROK15_QUEUE_NAME = (os.getenv("WORKSPACE_GROK15_QUEUE_NAME", "workspace_grok15") or "workspace_grok15").strip() or "workspace_grok15"
TG_TTS_QUEUE_NAME = (os.getenv("TG_TTS_QUEUE_NAME", "workspace_tg_tts") or "workspace_tg_tts").strip() or "workspace_tg_tts"
SEEDANCE25_QUEUE_NAME = (os.getenv("SEEDANCE25_QUEUE_NAME", "seedance25") or "seedance25").strip() or "seedance25"
WORKSPACE_MUSIC_QUEUE_NAME = (os.getenv("WORKSPACE_MUSIC_QUEUE_NAME", "workspace_music") or "workspace_music").strip() or "workspace_music"
WAN3_QUEUE_NAME = (os.getenv("WAN3_QUEUE_NAME", "wan3") or "wan3").strip() or "wan3"
WORKSPACE_IMAGE_QUEUE_NAME = (os.getenv("WORKSPACE_IMAGE_QUEUE_NAME", "workspace_image") or "workspace_image").strip() or "workspace_image"
TOPAZ_STALE_RECOVERY_SEC = max(2400, int(os.getenv("TOPAZ_STALE_RECOVERY_SEC", "2700") or "2700"))
TOPAZ_RECOVERY_ENQUEUE_TTL_SEC = max(3600, int(os.getenv("TOPAZ_RECOVERY_ENQUEUE_TTL_SEC", "3600") or "3600"))
KLING3_KIE_QUEUE_NAME = (os.getenv("KLING3_KIE_QUEUE_NAME", "kling3_kie") or "kling3_kie").strip() or "kling3_kie"
KLING3_TURBO_QUEUE_NAME = (os.getenv("KLING3_TURBO_QUEUE_NAME", "kling3_turbo") or "kling3_turbo").strip() or "kling3_turbo"
GROK_RELIABLE_QUEUE_NAME = (os.getenv("GROK_RELIABLE_QUEUE_NAME", "grok_reliable") or "grok_reliable").strip() or "grok_reliable"
VEO31_FAST_RELAX_QUEUE_NAME = (os.getenv("VEO31_FAST_RELAX_QUEUE_NAME", "veo31_fast_relax") or "veo31_fast_relax").strip() or "veo31_fast_relax"
VIDEO_CONCURRENCY = int(os.getenv("WORKSPACE_VIDEO_CONCURRENCY", "3"))
OMNI_CONCURRENCY = int(os.getenv("WORKSPACE_OMNI_CONCURRENCY", "3"))
MUSIC_CONCURRENCY = int(os.getenv("WORKSPACE_MUSIC_CONCURRENCY", "2"))
TTS_CONCURRENCY = int(os.getenv("WORKSPACE_TTS_CONCURRENCY", "4"))
TG_TTS_CONCURRENCY = int(os.getenv("TG_TTS_CONCURRENCY", "2"))
VEO_RELAX_CONCURRENCY = int(os.getenv("WORKSPACE_VEO_RELAX_CONCURRENCY", "2"))
GROK15_CONCURRENCY = int(os.getenv("WORKSPACE_GROK15_CONCURRENCY", "2"))
WAN3_CONCURRENCY = max(1, int(os.getenv("WAN3_CONCURRENCY", "2") or "2"))
WAN3_RELIABLE_STALE_SEC = max(120, int(os.getenv("WAN3_RELIABLE_STALE_SEC", "300") or "300"))
WAN3_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("WAN3_RELIABLE_TOUCH_SEC", "60") or "60"))
WAN3_REFUND_RECONCILE_SEC = max(15, int(os.getenv("WAN3_REFUND_RECONCILE_SEC", "60") or "60"))
WAN3_ORPHAN_REFUND_GRACE_SEC = max(120, int(os.getenv("WAN3_ORPHAN_REFUND_GRACE_SEC", "900") or "900"))
WAN3_REFUND_SCAN_BATCH_SIZE = max(25, min(1000, int(os.getenv("WAN3_REFUND_SCAN_BATCH_SIZE", "250") or "250")))
SEEDANCE25_RELIABLE_STALE_SEC = max(120, int(os.getenv("SEEDANCE25_RELIABLE_STALE_SEC", "300") or "300"))
SEEDANCE25_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("SEEDANCE25_RELIABLE_TOUCH_SEC", "60") or "60"))
SEEDANCE25_CONCURRENCY = max(1, int(os.getenv("SEEDANCE25_CONCURRENCY", "2") or "2"))
KLING3_KIE_RELIABLE_STALE_SEC = max(120, int(os.getenv("KLING3_KIE_RELIABLE_STALE_SEC", "300") or "300"))
KLING3_KIE_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("KLING3_KIE_RELIABLE_TOUCH_SEC", "60") or "60"))
KLING3_KIE_CONCURRENCY = max(1, int(os.getenv("KLING3_KIE_CONCURRENCY", "2") or "2"))
WORKSPACE_MUSIC_RELIABLE_STALE_SEC = max(120, int(os.getenv("WORKSPACE_MUSIC_RELIABLE_STALE_SEC", "300") or "300"))
WORKSPACE_MUSIC_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("WORKSPACE_MUSIC_RELIABLE_TOUCH_SEC", "60") or "60"))
WORKSPACE_MUSIC_RELIABLE_CONCURRENCY = max(1, int(os.getenv("WORKSPACE_MUSIC_RELIABLE_CONCURRENCY", "2") or "2"))
KLING3_TURBO_RELIABLE_STALE_SEC = max(120, int(os.getenv("KLING3_TURBO_RELIABLE_STALE_SEC", "300") or "300"))
KLING3_TURBO_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("KLING3_TURBO_RELIABLE_TOUCH_SEC", "60") or "60"))
KLING3_TURBO_RELIABLE_CONCURRENCY = max(1, int(os.getenv("KLING3_TURBO_RELIABLE_CONCURRENCY", "2") or "2"))
GROK_RELIABLE_CONCURRENCY = max(1, int(os.getenv("GROK_RELIABLE_CONCURRENCY", "2") or "2"))
GROK_RELIABLE_STALE_SEC = max(120, int(os.getenv("GROK_RELIABLE_STALE_SEC", "300") or "300"))
GROK_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("GROK_RELIABLE_TOUCH_SEC", "60") or "60"))
VEO31_FAST_RELAX_RELIABLE_CONCURRENCY = max(1, int(os.getenv("VEO31_FAST_RELAX_RELIABLE_CONCURRENCY", "2") or "2"))
VEO31_FAST_RELAX_RELIABLE_STALE_SEC = max(120, int(os.getenv("VEO31_FAST_RELAX_RELIABLE_STALE_SEC", "300") or "300"))
VEO31_FAST_RELAX_RELIABLE_TOUCH_SEC = max(15, int(os.getenv("VEO31_FAST_RELAX_RELIABLE_TOUCH_SEC", "60") or "60"))
DELAYED_PROMOTE_BATCH_SIZE = max(1, int(os.getenv("WORKSPACE_DELAYED_PROMOTE_BATCH_SIZE", "50") or "50"))

video_sem = asyncio.Semaphore(VIDEO_CONCURRENCY)
omni_sem = asyncio.Semaphore(OMNI_CONCURRENCY)
veo_relax_sem = asyncio.Semaphore(VEO_RELAX_CONCURRENCY)
grok15_sem = asyncio.Semaphore(GROK15_CONCURRENCY)
wan3_sem = asyncio.Semaphore(WAN3_CONCURRENCY)
seedance25_sem = asyncio.Semaphore(SEEDANCE25_CONCURRENCY)
kling3_kie_sem = asyncio.Semaphore(KLING3_KIE_CONCURRENCY)
workspace_music_reliable_sem = asyncio.Semaphore(WORKSPACE_MUSIC_RELIABLE_CONCURRENCY)
kling3_turbo_reliable_sem = asyncio.Semaphore(KLING3_TURBO_RELIABLE_CONCURRENCY)
grok_reliable_sem = asyncio.Semaphore(GROK_RELIABLE_CONCURRENCY)
veo31_fast_relax_reliable_sem = asyncio.Semaphore(VEO31_FAST_RELAX_RELIABLE_CONCURRENCY)
music_sem = asyncio.Semaphore(MUSIC_CONCURRENCY)
tts_sem = asyncio.Semaphore(TTS_CONCURRENCY)
tg_tts_sem = asyncio.Semaphore(TG_TTS_CONCURRENCY)


def _job_kind(job: Dict[str, Any]) -> str:
    return str(job.get("kind") or "").strip().lower()


def _sem_for_job(job: Dict[str, Any]) -> asyncio.Semaphore:
    kind = _job_kind(job)
    provider = str(job.get("provider") or "").strip().lower()
    model = str(job.get("model") or "").strip().lower()
    if kind == "tg_omni_flash_video_run" or (kind == "workspace_video_run" and provider == "google"):
        return omni_sem
    if kind == "tg_veo_relax_video_run" or (provider == "veo" and model == "veo-3.1-fast-relax"):
        return veo_relax_sem
    if (kind == "tg_grok_video_run" and model == "grok-imagine-video-1.5") or (kind == "workspace_video_run" and provider == "grok" and model == "grok-imagine-video-1.5"):
        return grok15_sem
    if kind in {"workspace_video_run", "workspace_switchx_ref_run", "tg_grok_video_run", "tg_kling3_turbo_video_run"}:
        return video_sem
    if kind == "workspace_music_run":
        return music_sem
    if kind == "tg_tts_run":
        return tg_tts_sem
    return tts_sem


async def _handle(job: Dict[str, Any]) -> None:
    kind = _job_kind(job)
    sem = _sem_for_job(job)
    async with sem:
        if kind == "workspace_video_run":
            await process_workspace_video_job(job)
            print(f"[workspace_media] completed video job={job.get('job_id')}", flush=True)
            return
        if kind == "workspace_switchx_ref_run":
            await process_workspace_switchx_ref_job(job)
            print(f"[workspace_media] completed switchx_ref job={job.get('job_id')}", flush=True)
            return
        if kind == "tg_grok_video_run":
            await enqueue_reliable_job(job, queue_name=GROK_RELIABLE_QUEUE_NAME)
            print("[workspace_media] migrated legacy Grok job to reliable queue job=" + str(job.get("job_id")), flush=True)
            return
        if kind == "tg_omni_flash_video_run":
            await process_tg_omni_flash_video_job(job)
            print(f"[workspace_media] completed tg_omni_flash job={job.get('job_id')}", flush=True)
            return
        if kind == "tg_veo_relax_video_run":
            await enqueue_reliable_job(job, queue_name=VEO31_FAST_RELAX_QUEUE_NAME)
            print(f"[workspace_media] migrated legacy Veo job to reliable queue job={job.get('job_id')}", flush=True)
            return
        if kind == "workspace_music_run":
            # Drain legacy list-queue entries into the reliable stream before
            # processing so they receive the same taskId recovery guarantees.
            await enqueue_reliable_job(job, queue_name=WORKSPACE_MUSIC_QUEUE_NAME)
            print(f"[workspace_media] migrated legacy music job to reliable queue job={job.get('job_id')}", flush=True)
            return
        if kind == "tg_kling3_turbo_video_run":
            await enqueue_reliable_job(job, queue_name=KLING3_TURBO_QUEUE_NAME)
            print(f"[workspace_media] migrated legacy Kling Turbo job to reliable queue job={job.get('job_id')}", flush=True)
            return
        if kind == "tg_tts_run":
            await process_tg_tts_job(job)
            print(f"[workspace_media] completed tg_tts job={job.get('job_id')}", flush=True)
            return
        if kind == "workspace_tts_run":
            await process_workspace_tts_job(job)
            print(f"[workspace_media] completed tts job={job.get('job_id')}", flush=True)
            return
        print(f"[workspace_media] skipped unsupported kind={kind} job={job.get('job_id')}", flush=True)


async def _consume_queue(queue_name: str, label: str, *, promote_delayed: bool = False) -> None:
    """Consume one Redis queue inside this worker process.

    Veo Relax intentionally uses its own queue, but this consumer runs inside the
    existing workspace media worker process. That keeps the Render topology unchanged
    while preventing Veo Relax jobs from mixing with the regular media queue.

    For Relax delayed jobs, this consumer first promotes due ZSET items into the
    normal list queue. The expensive provider call starts only after promotion,
    so the worker does not occupy a concurrency slot during the waiting period.
    """
    print(
        f"[workspace_media] consumer started label={label} queue={queue_name} "
        f"promote_delayed={promote_delayed}",
        flush=True,
    )
    tasks: set[asyncio.Task] = set()
    while True:
        if promote_delayed:
            await promote_due_delayed_jobs(queue_name=queue_name, limit=DELAYED_PROMOTE_BATCH_SIZE)
        job: Optional[Dict[str, Any]] = await dequeue_job(timeout_sec=5 if promote_delayed else 10, queue_name=queue_name)
        if not job:
            done = {t for t in tasks if t.done()}
            tasks -= done
            continue
        task = asyncio.create_task(_handle(job))
        tasks.add(task)
        done = {t for t in tasks if t.done()}
        tasks -= done


def _wan3_load_task_id_from_ledger(charge_ref_id: str) -> str:
    """Recover a created KIE taskId from the original Wan charge row."""
    ref = str(charge_ref_id or "").strip()
    if not ref or billing_supabase is None:
        return ""
    try:
        response = (
            billing_supabase.table("bot_balance_ledger")
            .select("id,meta")
            .eq("reason", "wan3_video")
            .eq("ref_id", ref)
            .limit(1)
            .execute()
        )
        rows = list(getattr(response, "data", None) or [])
        if not rows:
            return ""
        meta = (rows[0] or {}).get("meta")
        if not isinstance(meta, dict):
            return ""
        return str(meta.get("provider_task_id") or "").strip()
    except Exception as exc:
        print(f"[workspace_media/wan3] ledger taskId read failed ref={ref}: {exc}", flush=True)
        return ""


def _wan3_persist_task_id_to_ledger(charge_ref_id: str, task_id: str, job_id: str) -> bool:
    """Persist KIE taskId in JSONB meta of the existing ``wan3_video`` charge."""
    ref = str(charge_ref_id or "").strip()
    task = str(task_id or "").strip()
    if not ref or not task or billing_supabase is None:
        return False
    try:
        response = (
            billing_supabase.table("bot_balance_ledger")
            .select("id,meta")
            .eq("reason", "wan3_video")
            .eq("ref_id", ref)
            .limit(1)
            .execute()
        )
        rows = list(getattr(response, "data", None) or [])
        if not rows:
            return False
        row = rows[0] or {}
        row_id = str(row.get("id") or "").strip()
        if not row_id:
            return False
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        merged = dict(meta)
        merged.update({
            "provider": "kie",
            "provider_task_id": task,
            "wan3_job_id": str(job_id or ""),
            "provider_task_saved_at": int(time.time()),
            # Once a provider taskId is durable, this charge is no longer an
            # orphan-enqueue candidate. Reliable task resume owns recovery now.
            "wan3_recovery_open": False,
            "wan3_recovery_closed_reason": "provider_task_id_saved",
            "wan3_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
        })
        billing_supabase.table("bot_balance_ledger").update({"meta": merged}).eq("id", row_id).execute()
        return _wan3_load_task_id_from_ledger(ref) == task
    except Exception as exc:
        print(f"[workspace_media/wan3] ledger taskId persist failed ref={ref}: {exc}", flush=True)
        return False


async def _wan3_persist_task_id_reliably(*, job: Dict[str, Any], task_id: str) -> None:
    """Do not continue after createTask until taskId exists in Redis or Supabase."""
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    if not task:
        raise RuntimeError("Wan 3.0 KIE returned an empty taskId")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        db_ok = await asyncio.to_thread(
            _wan3_persist_task_id_to_ledger,
            charge_ref_id,
            task,
            job_id,
        )
        redis_ok = False
        if job_id:
            try:
                await set_reliable_job_state(
                    queue_name=WAN3_QUEUE_NAME,
                    job_id=job_id,
                    updates={"task_id": task, "phase": "provider_running"},
                )
                redis_state = await get_reliable_job_state(
                    queue_name=WAN3_QUEUE_NAME,
                    job_id=job_id,
                )
                redis_ok = str((redis_state or {}).get("task_id") or "").strip() == task
            except Exception as exc:
                print(
                    f"[workspace_media/wan3] Redis taskId persist retry job={job_id} attempt={attempt}: {exc}",
                    flush=True,
                )
        if db_ok and redis_ok:
            try:
                await wan3_release_enqueue_marker(queue_name=WAN3_QUEUE_NAME, job_id=job_id)
            except Exception as exc:
                print(f"[workspace_media/wan3] enqueue marker release deferred job={job_id}: {exc}", flush=True)
            return
        if db_ok or redis_ok:
            print(
                f"[workspace_media/wan3] taskId redundancy incomplete; retrying before provider polling "
                f"job={job_id} redis={redis_ok} supabase={db_ok}",
                flush=True,
            )
        if attempt == 1 or attempt % 12 == 0:
            print(
                f"[workspace_media/wan3] CRITICAL: taskId not durable yet; retrying "
                f"job={job_id} taskId={task} attempt={attempt}",
                flush=True,
            )
        await asyncio.sleep(min(5.0, 0.5 * attempt))


class _Wan3LeaseLost(RuntimeError):
    pass


async def _wan3_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(WAN3_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job)
        if owned is False:
            raise _Wan3LeaseLost(f"Wan 3.0 reliable lease lost for job={job.get('job_id')}")
        # owned=None is a transient Redis problem. Keep the provider request
        # running for now; if another consumer reclaims the entry, the next
        # successful heartbeat observes ownership loss and cancels this handler.


def _wan3_charge_age_seconds(created_at: Any) -> Optional[float]:
    raw = str(created_at or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return None


async def _wan3_reconcile_refunds_once() -> None:
    try:
        rows = await asyncio.to_thread(list_wan3_recovery_charges, batch_size=WAN3_REFUND_SCAN_BATCH_SIZE)
    except Exception as exc:
        print(f"[workspace_media/wan3] refund reconcile ledger scan failed: {exc}", flush=True)
        return

    for row in rows:
        try:
            ref_id = str(row.get("ref_id") or "").strip()
            user_id = int(row.get("telegram_user_id") or 0)
            delta = int(row.get("delta_tokens") or 0)
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            job_id = str(meta.get("wan3_job_id") or "").strip()
            queue_name = str(meta.get("wan3_queue_name") or WAN3_QUEUE_NAME).strip() or WAN3_QUEUE_NAME
            refund_reason = str(meta.get("wan3_refund_reason") or "wan3_video_refund").strip() or "wan3_video_refund"
            tokens = int(meta.get("wan3_refund_tokens") or abs(delta) or 0)
            if not ref_id or not user_id or not job_id or tokens <= 0:
                continue
            charge_reason = str(row.get("reason") or "wan3_video").strip()
            topaz_terminal_failure_confirmed = False

            # Topaz Workspace jobs use the legacy workspace_image list queue,
            # not the Wan3 reliable Stream. A missing Stream receipt therefore
            # says nothing about whether a Topaz job is still queued. Inspect its
            # durable Workspace row before considering any orphan refund.
            if charge_reason == "workspace_topaz_photo":
                try:
                    response = (
                        billing_supabase.table("workspace_image_generations")
                        .select("id,status,image_url,provider_task_id,error_code,updated_at,source_image_url,preset_slug,model,mode,prompt,resolution,aspect_ratio")
                        .eq("id", str(meta.get("generation_id") or job_id))
                        .eq("user_id", str(user_id))
                        .limit(1)
                        .execute()
                    )
                    generation_rows = list(getattr(response, "data", None) or [])
                    generation = generation_rows[0] if generation_rows and isinstance(generation_rows[0], dict) else {}
                except Exception as exc:
                    print(f"[workspace_media/topaz] generation lookup failed ref={ref_id}: {exc}", flush=True)
                    continue

                generation_status = str(generation.get("status") or "").strip().lower()
                generation_task_id = str(generation.get("provider_task_id") or "").strip()
                generation_error_code = str(generation.get("error_code") or "").strip()
                if generation_error_code == "topaz_provider_submission_started" and not generation_task_id:
                    try:
                        patch_wan3_charge_meta(
                            ref_id,
                            {
                                "topaz_manual_review_required": True,
                                "topaz_provider_submission_started": True,
                                "topaz_recovery_note": "Workspace pre-submit marker exists without a provider task ID; provider acceptance is ambiguous.",
                            },
                            charge_reason=charge_reason,
                        )
                    except Exception as exc:
                        print(f"[workspace_media/topaz] ambiguous-submit marker failed ref={ref_id}: {exc}", flush=True)
                    continue
                if generation_status == "completed" and generation.get("image_url"):
                    try:
                        patch_wan3_charge_meta(
                            ref_id,
                            {
                                "wan3_recovery_open": False,
                                "wan3_recovery_closed_reason": "topaz_workspace_completed",
                                "wan3_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
                            },
                            charge_reason=charge_reason,
                        )
                    except Exception as exc:
                        print(f"[workspace_media/topaz] completion ledger close failed ref={ref_id}: {exc}", flush=True)
                    continue
                topaz_terminal_failure_confirmed = (
                    generation_task_id
                    and generation_status in {"failed", "cancelled"}
                    and generation_error_code == "topaz_provider_terminal_failure"
                )
                if generation_task_id and not topaz_terminal_failure_confirmed:
                    # The original list-queue item is destructive (BLPOP). If
                    # its worker died after saving the provider ID, safely enqueue
                    # a resume job for that exact prediction after the normal
                    # Topaz polling window has elapsed. The provider ID is reused;
                    # this path must never create a second paid prediction.
                    stale_age = _wan3_charge_age_seconds(generation.get("updated_at"))
                    if (
                        generation_status == "processing"
                        and stale_age is not None
                        and stale_age >= TOPAZ_STALE_RECOVERY_SEC
                    ):
                        generation_id = str(generation.get("id") or meta.get("generation_id") or job_id).strip()
                        source_url = str(generation.get("source_image_url") or "").strip()
                        if not generation_id or not source_url:
                            print(f"[workspace_media/topaz] stale task lacks durable source ref={ref_id}", flush=True)
                            continue
                        resume_job = {
                            "job_id": generation_id,
                            "kind": "workspace_image_run",
                            "generation_id": generation_id,
                            "user_id": user_id,
                            "provider": "topaz_photo",
                            "model": generation.get("model"),
                            "mode": generation.get("mode"),
                            "prompt": generation.get("prompt") or "",
                            "resolution": generation.get("resolution"),
                            "aspect_ratio": generation.get("aspect_ratio"),
                            "preset_slug": generation.get("preset_slug"),
                            "source_image_url": source_url,
                            "resume_task_id": generation_task_id,
                            "provider_task_id": generation_task_id,
                            "charge_tokens": tokens,
                            "charge_ref_id": ref_id,
                            "refund_reason": refund_reason,
                            "origin": "workspace_image",
                        }
                        try:
                            await enqueue_job(
                                resume_job,
                                queue_name=WORKSPACE_IMAGE_QUEUE_NAME,
                                dedupe_ttl_sec=TOPAZ_RECOVERY_ENQUEUE_TTL_SEC,
                            )
                            patch_wan3_charge_meta(
                                ref_id,
                                {
                                    "topaz_recovery_requeued_at": datetime.now(timezone.utc).isoformat(),
                                    "topaz_recovery_queue": WORKSPACE_IMAGE_QUEUE_NAME,
                                    "topaz_recovery_task_id": generation_task_id,
                                },
                                charge_reason=charge_reason,
                            )
                            print(f"[workspace_media/topaz] stale prediction requeued generation={generation_id}", flush=True)
                        except Exception as exc:
                            print(f"[workspace_media/topaz] stale prediction requeue failed ref={ref_id}: {exc}", flush=True)
                    # A known prediction ID is always resumed, never orphan-refunded.
                    continue
                if generation_status not in {"failed", "cancelled"} and not topaz_terminal_failure_confirmed:
                    try:
                        patch_wan3_charge_meta(
                            ref_id,
                            {
                                "topaz_manual_review_required": True,
                                "topaz_recovery_note": "Workspace job is not terminal; legacy queue state cannot be inferred from Wan3 Stream receipts.",
                            },
                            charge_reason=charge_reason,
                        )
                    except Exception as exc:
                        print(f"[workspace_media/topaz] manual-review marker failed ref={ref_id}: {exc}", flush=True)
                    continue

            if (
                bool(meta.get("wan3_manual_review_required"))
                or bool(meta.get("kling3_provider_submission_started"))
                or bool(meta.get("kling3_turbo_manual_review_required"))
                or bool(meta.get("kling3_turbo_submission_started"))
                or (
                    bool(meta.get("topaz_provider_submission_started"))
                    and not topaz_terminal_failure_confirmed
                )
                or (
                    bool(meta.get("topaz_manual_review_required"))
                    and not topaz_terminal_failure_confirmed
                )
            ):
                # An ambiguous provider submission must never be auto-refunded.
                # The pre-submit marker is durable before createTask; if the worker
                # dies before taskId persistence, provider acceptance is unknown.
                # Keep the debit open for manual reconciliation even after the
                # Redis enqueue receipt expires or the Stream entry is lost.
                continue

            # A provider taskId is stronger evidence than Redis: this charge already
            # crossed the provider boundary and must be resumed, never orphan-refunded.
            # If a prior worker failed to bound the persistent enqueue marker after
            # saving taskId, cleanup it here without refreshing an existing TTL.
            if str(meta.get("provider_task_id") or "").strip() and not topaz_terminal_failure_confirmed:
                try:
                    await wan3_release_enqueue_marker(queue_name=queue_name, job_id=job_id)
                except Exception:
                    pass
                continue
            try:
                if await asyncio.to_thread(wan3_refund_exists, ref_id, reason=refund_reason):
                    try:
                        await wan3_release_enqueue_marker(queue_name=queue_name, job_id=job_id)
                    except Exception:
                        pass
                    try:
                        await asyncio.to_thread(
                            mark_wan3_refund_reconciled, ref_id,
                            stage="refund_already_exists", charge_reason=charge_reason
                        )
                    except Exception:
                        pass
                    continue
            except Exception as exc:
                print(f"[workspace_media/wan3] refund existence check failed ref={ref_id}: {exc}", flush=True)
                continue

            if topaz_terminal_failure_confirmed:
                # Topaz uses the legacy workspace_image list queue, not the
                # Wan3 reliable Stream. A provider-confirmed terminal failure
                # with the exact persisted prediction ID is sufficient evidence
                # to settle the exact source debit; do not gate this refund on
                # an unrelated Stream receipt.
                refunded = await asyncio.to_thread(
                    refund_wan3_once,
                    user_id,
                    tokens,
                    reason=refund_reason,
                    ref_id=ref_id,
                    meta={
                        "origin": "workspace_topaz_terminal_failure",
                        "stage": "provider_terminal_failure",
                        "generation_id": str(generation.get("id") or job_id),
                        "provider_task_id": generation_task_id,
                        "provider_status": meta.get("topaz_provider_terminal_status"),
                    },
                )
                if not refunded:
                    raise RuntimeError(f"Topaz terminal refund was not confirmed ref={ref_id}")
                await asyncio.to_thread(
                    mark_wan3_refund_reconciled,
                    ref_id,
                    stage="topaz_provider_terminal_failure",
                    charge_reason=charge_reason,
                )
                print(
                    f"[workspace_media/topaz] confirmed terminal failure refunded "
                    f"generation={generation.get('id') or job_id} ref={ref_id} tokens={tokens}",
                    flush=True,
                )
                continue

            known = await wan3_reliable_enqueue_known(queue_name=queue_name, job_id=job_id, make_durable=True)
            if known is None:
                continue
            if known:
                # The dedupe key is now persistent until the provider taskId is
                # durably stored, so even a multi-day worker outage cannot turn a
                # queued job into a false refund.
                continue

            age_sec = _wan3_charge_age_seconds(row.get("created_at"))
            pending = bool(meta.get("wan3_refund_pending"))
            if not pending and (age_sec is None or age_sec < WAN3_ORPHAN_REFUND_GRACE_SEC):
                continue

            await asyncio.to_thread(
                refund_wan3_once,
                user_id,
                tokens,
                reason=refund_reason,
                ref_id=ref_id,
                meta={
                    "origin": str(meta.get("origin") or "wan3_reconciler"),
                    "stage": "orphan_enqueue_reconcile",
                    "wan3_job_id": job_id,
                    "queue_name": queue_name,
                },
            )
            try:
                await asyncio.to_thread(
                    mark_wan3_refund_reconciled, ref_id,
                    stage="orphan_enqueue_reconcile", charge_reason=charge_reason
                )
            except Exception:
                pass
            print(f"[workspace_media/video] reconciled orphan charge reason={charge_reason} ref={ref_id} job={job_id} tokens={tokens}", flush=True)
        except Exception as exc:
            print(f"[workspace_media/wan3] refund reconcile row failed: {exc}", flush=True)


async def _wan3_refund_reconciler_loop() -> None:
    # Small initial delay lets queue consumers establish Redis connections first.
    await asyncio.sleep(5.0)
    while True:
        try:
            await _wan3_reconcile_refunds_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[workspace_media/wan3] refund reconciler unexpected error: {exc}", flush=True)
        await asyncio.sleep(WAN3_REFUND_RECONCILE_SEC)


async def _wan3_quarantine_unknown_submission(job: Dict[str, Any]) -> None:
    """Stop replaying a paid submission whose KIE response/taskId was lost.

    Keep the durable state and enqueue marker for manual reconciliation. The
    charge remains open; this path must never refund or submit another task.
    """
    job_id = str(job.get("job_id") or "").strip()
    if not job_id:
        raise RuntimeError("Wan 3.0 manual-review quarantine requires job_id")
    await set_reliable_job_state(
        queue_name=WAN3_QUEUE_NAME,
        job_id=job_id,
        updates={
            "terminal": "manual_review",
            "phase": "manual_review",
            "manual_review_reason": "provider_submission_outcome_unknown_without_task_id",
        },
        ttl_sec=30 * 24 * 3600,
    )
    print(f"[workspace_media] wan3 submission outcome unknown; quarantined job={job_id}", flush=True)
    await ack_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job)


async def _wan3_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:wan3:{os.getpid()}:{slot}"
    print(f"[workspace_media] wan3 reliable slot={slot} queue={WAN3_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=WAN3_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=WAN3_RELIABLE_STALE_SEC,
            )
            if not job:
                continue

            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=WAN3_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal == "manual_review":
                # Keep the durable state and enqueue marker: this job had an
                # ambiguous provider submission with no recoverable taskId.
                # ACK only the stream entry so no worker can submit it again.
                print(f"[workspace_media] wan3 quarantined for manual review job={job_id}", flush=True)
                await ack_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job)
                job = None
                continue
            if terminal in {"completed", "failed"}:
                print(f"[workspace_media] wan3 skip terminal replay job={job_id} terminal={terminal}", flush=True)
                acked = await ack_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job)
                # Preserve terminal state; release only the enqueue dedupe marker.
                if acked and job_id:
                    try:
                        await wan3_release_enqueue_marker(queue_name=WAN3_QUEUE_NAME, job_id=job_id)
                    except Exception:
                        pass
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
            phase = str((state or {}).get("phase") or "").strip().lower()
            if not resume_task_id and phase == "provider_submission_started":
                # The prior worker may have lost the KIE createTask response.
                # Without taskId it is unsafe to retry or refund automatically.
                await _wan3_quarantine_unknown_submission(job)
                job = None
                continue
            charge_ref_id = str(job.get("charge_ref_id") or "").strip()
            if not resume_task_id and charge_ref_id:
                resume_task_id = await asyncio.to_thread(_wan3_load_task_id_from_ledger, charge_ref_id)
                if resume_task_id:
                    job["provider_task_id"] = resume_task_id
                    if job_id:
                        try:
                            await set_reliable_job_state(
                                queue_name=WAN3_QUEUE_NAME,
                                job_id=job_id,
                                updates={"task_id": resume_task_id, "phase": "provider_running"},
                            )
                        except Exception:
                            pass
                    print(f"[workspace_media] wan3 recovered taskId from billing ledger job={job_id}", flush=True)
            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id

            async def _persist_task_id(task_id: str) -> None:
                await _wan3_persist_task_id_reliably(job=job, task_id=task_id)

            if not resume_task_id and job_id:
                # Persist the submission boundary BEFORE calling KIE. If this
                # worker dies or loses the createTask response, the next lease
                # holder quarantines the job instead of issuing another charge.
                await set_reliable_job_state(
                    queue_name=WAN3_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "phase": "provider_submission_started",
                        "charge_ref_id": charge_ref_id,
                    },
                    ttl_sec=30 * 24 * 3600,
                )

            async def _run_job() -> bool:
                async with wan3_sem:
                    if _job_kind(job) == "tg_wan3_video_run":
                        return bool(await process_tg_wan3_video_job(job, on_provider_task_id=_persist_task_id))
                    return bool(await process_workspace_video_job(job, on_provider_task_id=_persist_task_id))

            heartbeat = asyncio.create_task(_wan3_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait({handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED)

            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    if isinstance(lease_exc, _Wan3LeaseLost):
                        print(f"[workspace_media] wan3 lease lost; stop old handler slot={slot} job={job_id}", flush=True)
                        # Ownership already moved to another consumer. Do not ACK
                        # or requeue from the old worker.
                        job = None
                        heartbeat = None
                        handler_task = None
                        continue
                    raise lease_exc

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None

            if job_id:
                await set_reliable_job_state(
                    queue_name=WAN3_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                    ttl_sec=30 * 24 * 3600,
                )
            acked = await ack_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job)
            # Keep terminal reliable state for analytics reconciliation (30-day TTL).
            if acked and job_id:
                try:
                    await wan3_release_enqueue_marker(queue_name=WAN3_QUEUE_NAME, job_id=job_id)
                except Exception:
                    pass
            print(f"[workspace_media] wan3 {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=WAN3_QUEUE_NAME, job=job))
                    print(f"[workspace_media] wan3 requeued active job on shutdown slot={slot} job={job.get('job_id')}", flush=True)
                except Exception as requeue_exc:
                    print(f"[workspace_media] wan3 FAILED to requeue shutdown job slot={slot}: {requeue_exc}", flush=True)
            raise
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
            # Leave an ordinary retryable failure unacked. A stale reclaim resumes
            # the persisted KIE taskId instead of creating a second paid task.
            print(f"[workspace_media] wan3 retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)



async def _seedance25_persist_task_id_reliably(*, job: Dict[str, Any], task_id: str) -> None:
    """Persist the KIE taskId in Redis before any provider polling begins.

    The Redis reliable stream and state store are the recovery boundary for this
    worker. This deliberately does not write to Supabase or alter the billing ledger.
    """
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    if not task or not job_id:
        raise RuntimeError("Seedance 2.5 taskId persistence requires task_id and job_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        try:
            await set_reliable_job_state(
                queue_name=SEEDANCE25_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            stored = await get_reliable_job_state(queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id)
            if str((stored or {}).get("task_id") or "").strip() == task:
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(
                    f"[workspace_media/seedance25] CRITICAL: Redis taskId persistence pending "
                    f"job={job_id} attempt={attempt}: {exc}",
                    flush=True,
                )
        if attempt == 1 or attempt % 12 == 0:
            print(
                f"[workspace_media/seedance25] CRITICAL: taskId not durable yet; retrying "
                f"job={job_id} attempt={attempt}",
                flush=True,
            )
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _seedance25_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(SEEDANCE25_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Seedance 2.5 reliable lease lost for job={job.get('job_id')}")


async def _seedance25_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:seedance25:{os.getpid()}:{slot}"
    print(f"[workspace_media] seedance25 reliable slot={slot} queue={SEEDANCE25_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=SEEDANCE25_QUEUE_NAME, consumer_name=consumer,
                timeout_sec=10, stale_after_sec=SEEDANCE25_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                await ack_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
                # Keep the terminal reliable state for analytics reconciliation.
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id

            async def _persist_task_id(task_id: str) -> None:
                await _seedance25_persist_task_id_reliably(job=job, task_id=task_id)

            async def _run_job() -> bool:
                async with seedance25_sem:
                    return bool(await process_tg_seedance25_video_job(job, on_provider_task_id=_persist_task_id))

            heartbeat = asyncio.create_task(_seedance25_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait({handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media] seedance25 lease lost; stop old handler job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id,
                    updates={"task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                             "terminal": "completed" if ok else "failed",
                             "phase": "completed" if ok else "failed"},
                    ttl_sec=30 * 24 * 3600,
                )
            acked = await ack_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
            # Keep terminal reliable state for analytics reconciliation (30-day TTL).
            print(f"[workspace_media] seedance25 {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job))
                    print(f"[workspace_media] seedance25 requeued active job on shutdown job={job.get('job_id')}", flush=True)
                except Exception as requeue_exc:
                    print(f"[workspace_media] seedance25 FAILED to requeue shutdown job: {requeue_exc}", flush=True)
            raise
        except Seedance25SubmissionUnknownError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            if job_id:
                # Do not let this slot process another job until the manual-review
                # marker is durable in Redis. Replaying createTask after an unknown
                # provider response could create a second paid generation.
                while True:
                    try:
                        await set_reliable_job_state(
                            queue_name=SEEDANCE25_QUEUE_NAME, job_id=job_id,
                            updates={
                                "terminal": "review_required",
                                "phase": "review_required",
                                "error_code": "provider_submission_unknown",
                                "charge_ref_id": str((job or {}).get("charge_ref_id") or ""),
                                "user_id": int((job or {}).get("user_id") or 0),
                                "chat_id": int((job or {}).get("chat_id") or 0),
                            },
                            ttl_sec=30 * 24 * 3600,
                        )
                        await ack_reliable_job(queue_name=SEEDANCE25_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print(
                            f"[workspace_media/seedance25] review settlement retry job={job_id}: {state_exc}",
                            flush=True,
                        )
                        await asyncio.sleep(5.0)
            print(f"[workspace_media/seedance25] manual settlement required job={job_id}: {exc}", flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
            print(f"[workspace_media/seedance25] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)





async def _kling3_kie_persist_task_id(*, job: Dict[str, Any], task_id: str) -> None:
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    if not task or not job_id or not charge_ref_id:
        raise RuntimeError("Kling 3.0 - New taskId persistence requires task_id, job_id and charge_ref_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        try:
            # The source billing ledger is the durable recovery anchor. Save
            # the provider taskId there before touching Redis: Redis may be lost,
            # but a ledger-confirmed taskId prevents duplicate provider submission.
            ledger_saved = await asyncio.to_thread(
                patch_wan3_charge_meta,
                charge_ref_id,
                {
                    "provider_task_id": task,
                    "wan3_recovery_open": False,
                    "wan3_refund_pending": False,
                    "wan3_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
                    "wan3_recovery_closed_reason": "provider_task_id_saved",
                },
                charge_reason="kling3_kie_create",
            )
            if not ledger_saved:
                raise RuntimeError("Kling taskId was not confirmed in the source billing ledger")
            await set_reliable_job_state(
                queue_name=KLING3_KIE_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=KLING3_KIE_QUEUE_NAME, job_id=job_id)
            if str((state or {}).get("task_id") or "").strip() == task:
                return
            raise RuntimeError("Kling taskId is in the billing ledger but Redis confirmation is pending")
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/kling3_kie] taskId persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _kling3_kie_mark_provider_submission_started(job: Dict[str, Any]) -> None:
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    if not charge_ref_id:
        raise RuntimeError("Kling provider submission marker requires charge_ref_id")
    saved = await asyncio.to_thread(
        patch_wan3_charge_meta,
        charge_ref_id,
        {
            "kling3_provider_submission_started": True,
            "kling3_provider_submission_started_at": datetime.now(timezone.utc).isoformat(),
        },
        charge_reason="kling3_kie_create",
    )
    if not saved:
        raise RuntimeError("Kling provider submission marker was not confirmed in billing ledger")


async def _kling3_kie_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(KLING3_KIE_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=KLING3_KIE_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Kling 3.0 - New reliable lease lost for job={job.get('job_id')}")


async def _kling3_kie_resolve_task_id(*, job: Dict[str, Any], state: Optional[Dict[str, Any]]) -> str:
    """Resolve provider task identity from Redis first, then the source billing ledger."""
    task_id = str(
        (state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or ""
    ).strip()
    if task_id:
        return task_id

    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    if not charge_ref_id or not job_id:
        raise RuntimeError("Kling recovery requires charge_ref_id and job_id when Redis task state is absent")

    ledger_meta = await asyncio.to_thread(
        get_wan3_charge_meta,
        charge_ref_id,
        charge_reason="kling3_kie_create",
    )
    task_id = str((ledger_meta or {}).get("provider_task_id") or "").strip()
    if task_id:
        await set_reliable_job_state(
            queue_name=KLING3_KIE_QUEUE_NAME,
            job_id=job_id,
            updates={"task_id": task_id, "phase": "provider_running", "recovered_from": "billing_ledger"},
            ttl_sec=30 * 24 * 3600,
        )
        return task_id

    # A provider request may have been accepted just before the previous worker
    # died, before its taskId was durably recorded. Never issue another createTask.
    meta = ledger_meta if isinstance(ledger_meta, dict) else {}
    if bool(meta.get("wan3_manual_review_required")) or bool(meta.get("kling3_provider_submission_started")):
        raise Kling3KieSubmissionUnknownError(
            f"Kling provider submission is ambiguous without taskId; job={job_id}"
        )
    return ""


async def _kling3_kie_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:kling3_kie:{os.getpid()}:{slot}"
    print(f"[workspace_media] kling3_kie reliable slot={slot} queue={KLING3_KIE_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=KLING3_KIE_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=KLING3_KIE_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=KLING3_KIE_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                await ack_reliable_job(queue_name=KLING3_KIE_QUEUE_NAME, job=job)
                # Keep the terminal reliable state for analytics reconciliation.
                job = None
                continue

            # Redis may have lost task state after KIE accepted the request.
            # Resolve from the durable source debit before any provider create call.
            resume_task_id = await _kling3_kie_resolve_task_id(job=job, state=state)
            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id

            async def _persist(task_id: str) -> None:
                await _kling3_kie_persist_task_id(job=job, task_id=task_id)

            async def _run_job() -> bool:
                async with kling3_kie_sem:
                    return bool(await process_tg_kling3_kie_video_job(
                        job,
                        on_provider_task_id=_persist,
                        before_provider_submit=lambda: _kling3_kie_mark_provider_submission_started(job),
                    ))

            heartbeat = asyncio.create_task(_kling3_kie_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/kling3_kie] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=KLING3_KIE_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                    ttl_sec=30 * 24 * 3600,
                )
            acked = await ack_reliable_job(queue_name=KLING3_KIE_QUEUE_NAME, job=job)
            # Keep terminal reliable state for analytics reconciliation (30-day TTL).
            print(f"[workspace_media] kling3_kie {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=KLING3_KIE_QUEUE_NAME, job=job))
                except Exception as requeue_exc:
                    print(f"[workspace_media/kling3_kie] shutdown requeue failed: {requeue_exc}", flush=True)
            raise
        except Kling3KieSubmissionUnknownError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            if job_id:
                while True:
                    try:
                        await set_reliable_job_state(
                            queue_name=KLING3_KIE_QUEUE_NAME,
                            job_id=job_id,
                            updates={
                                "terminal": "review_required",
                                "phase": "review_required",
                                "error_code": "provider_submission_unknown",
                                "charge_ref_id": str((job or {}).get("charge_ref_id") or ""),
                                "user_id": int((job or {}).get("user_id") or 0),
                                "chat_id": int((job or {}).get("chat_id") or 0),
                            },
                            ttl_sec=30 * 24 * 3600,
                        )
                        charge_ref_id = str((job or {}).get("charge_ref_id") or "").strip()
                        if not charge_ref_id:
                            raise RuntimeError("Kling manual review settlement has no charge_ref_id")
                        ledger_saved = await asyncio.to_thread(
                            patch_wan3_charge_meta,
                            charge_ref_id,
                            {
                                "wan3_manual_review_required": True,
                                "wan3_recovery_open": False,
                                "wan3_refund_pending": False,
                                "wan3_manual_review_reason": "provider_submission_unknown",
                                "wan3_manual_review_at": datetime.now(timezone.utc).isoformat(),
                            },
                            charge_reason="kling3_kie_create",
                        )
                        if not ledger_saved:
                            raise RuntimeError("Kling manual review state was not confirmed in billing ledger")
                        await ack_reliable_job(queue_name=KLING3_KIE_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print(f"[workspace_media/kling3_kie] review settlement retry job={job_id}: {state_exc}", flush=True)
                        await asyncio.sleep(5.0)
            print(f"[workspace_media/kling3_kie] manual settlement required job={job_id}: {exc}", flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            print(f"[workspace_media/kling3_kie] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)





async def _workspace_music_persist_task_id(*, job: Dict[str, Any], task_id: str, backend: str) -> None:
    task = str(task_id or "").strip()
    provider = str(backend or "").strip().lower()
    job_id = str(job.get("job_id") or "").strip()
    if not task or not provider or not job_id:
        raise RuntimeError("Workspace music task persistence requires task_id, backend and job_id")
    job["resume_task_id"] = task
    job["resume_backend"] = provider
    attempt = 0
    while True:
        attempt += 1
        try:
            await set_reliable_job_state(
                queue_name=WORKSPACE_MUSIC_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "backend": provider, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job_id=job_id)
            if (str((state or {}).get("task_id") or "").strip() == task
                    and str((state or {}).get("backend") or "").strip().lower() == provider):
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/music] task state persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _workspace_music_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(WORKSPACE_MUSIC_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Workspace music reliable lease lost for job={job.get('job_id')}")


async def _workspace_music_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:music:{os.getpid()}:{slot}"
    print(f"[workspace_media] workspace music reliable slot={slot} queue={WORKSPACE_MUSIC_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=WORKSPACE_MUSIC_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=WORKSPACE_MUSIC_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                await ack_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job)
                # Keep the terminal reliable state for analytics reconciliation.
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or "").strip()
            resume_backend = str((state or {}).get("backend") or job.get("resume_backend") or "").strip().lower()
            phase = str((state or {}).get("phase") or "").strip().lower()
            if not resume_task_id and phase == "provider_submission_started":
                await set_reliable_job_state(
                    queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job_id=job_id,
                    updates={"terminal": "review_required", "phase": "review_required",
                             "error_code": "provider_submission_unknown",
                             "generation_id": str(job.get("generation_id") or ""),
                             "charge_ref_id": str(job.get("charge_ref_id") or ""),
                             "user_id": int(job.get("user_id") or 0)},
                    ttl_sec=30 * 24 * 3600,
                )
                await ack_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job)
                print(f"[workspace_media/music] quarantined ambiguous submission job={job_id}", flush=True)
                job = None
                continue

            async def _persist(task_id: str, backend: str) -> None:
                await _workspace_music_persist_task_id(job=job, task_id=task_id, backend=backend)

            async def _run_job() -> bool:
                async with workspace_music_reliable_sem:
                    return bool(await process_workspace_music_job(
                        job,
                        on_provider_task_id=_persist,
                        resume_task_id=resume_task_id,
                        resume_backend=resume_backend,
                    ))

            if not resume_task_id:
                await set_reliable_job_state(
                    queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job_id=job_id,
                    updates={"phase": "provider_submission_started",
                             "generation_id": str(job.get("generation_id") or ""),
                             "charge_ref_id": str(job.get("charge_ref_id") or "")},
                    ttl_sec=30 * 24 * 3600,
                )
            heartbeat = asyncio.create_task(_workspace_music_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/music] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=WORKSPACE_MUSIC_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "backend": str(job.get("resume_backend") or resume_backend or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                    ttl_sec=30 * 24 * 3600,
                )
            acked = await ack_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job)
            # Keep terminal reliable state for analytics reconciliation (30-day TTL).
            print(f"[workspace_media] music {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job))
                except Exception as requeue_exc:
                    print(f"[workspace_media/music] shutdown requeue failed: {requeue_exc}", flush=True)
            raise
        except WorkspaceMusicSubmissionUnknownError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            if job_id:
                while True:
                    try:
                        await set_reliable_job_state(
                            queue_name=WORKSPACE_MUSIC_QUEUE_NAME,
                            job_id=job_id,
                            updates={
                                "terminal": "review_required",
                                "phase": "review_required",
                                "error_code": "provider_submission_unknown",
                                "task_id": "",
                                "backend": "",
                                "generation_id": str((job or {}).get("generation_id") or ""),
                                "charge_ref_id": str((job or {}).get("charge_ref_id") or ""),
                                "user_id": int((job or {}).get("user_id") or 0),
                            },
                            ttl_sec=30 * 24 * 3600,
                        )
                        await ack_reliable_job(queue_name=WORKSPACE_MUSIC_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print(f"[workspace_media/music] review settlement retry job={job_id}: {state_exc}", flush=True)
                        await asyncio.sleep(5.0)
            print(f"[workspace_media/music] manual settlement required job={job_id}: {exc}", flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            print(f"[workspace_media/music] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)





async def _kling3_turbo_persist_task_id(*, job: Dict[str, Any], task_id: str) -> None:
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    if not task or not job_id or not charge_ref_id:
        raise RuntimeError("Kling Turbo taskId persistence requires task_id, job_id and charge_ref_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        try:
            ledger_saved = await asyncio.to_thread(
                patch_wan3_charge_meta,
                charge_ref_id,
                {
                    "provider_task_id": task,
                    "kling3_turbo_recovery_open": False,
                    "kling3_turbo_submission_started": True,
                    "kling3_turbo_recovery_closed_at": datetime.now(timezone.utc).isoformat(),
                },
                charge_reason="kling3_turbo_create",
            )
            if not ledger_saved:
                raise RuntimeError("Kling Turbo taskId was not persisted in the source billing ledger")
            await set_reliable_job_state(
                queue_name=KLING3_TURBO_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=KLING3_TURBO_QUEUE_NAME, job_id=job_id)
            if str((state or {}).get("task_id") or "").strip() == task:
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/kling3_turbo] taskId persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _kling3_turbo_resolve_task_id(*, job: Dict[str, Any], state: Optional[Dict[str, Any]]) -> str:
    task_id = str(
        (state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or ""
    ).strip()
    if task_id:
        return task_id
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    if not charge_ref_id or not job_id:
        raise RuntimeError("Kling Turbo recovery requires charge_ref_id and job_id")
    meta = await asyncio.to_thread(
        get_wan3_charge_meta, charge_ref_id, charge_reason="kling3_turbo_create"
    )
    meta = meta if isinstance(meta, dict) else {}
    task_id = str(meta.get("provider_task_id") or "").strip()
    if task_id:
        await set_reliable_job_state(
            queue_name=KLING3_TURBO_QUEUE_NAME,
            job_id=job_id,
            updates={"task_id": task_id, "phase": "provider_running", "recovered_from": "billing_ledger"},
            ttl_sec=30 * 24 * 3600,
        )
        return task_id
    if meta.get("kling3_turbo_submission_started") or meta.get("kling3_turbo_manual_review_required"):
        raise Kling3TurboSubmissionUnknownError(
            f"Kling Turbo submission is ambiguous without taskId; job={job_id}"
        )
    return ""


async def _kling3_turbo_mark_provider_submission_started(job: Dict[str, Any]) -> None:
    charge_ref_id = str(job.get("charge_ref_id") or "").strip()
    if not charge_ref_id:
        raise RuntimeError("Kling Turbo pre-submit marker requires charge_ref_id")
    saved = await asyncio.to_thread(
        patch_wan3_charge_meta,
        charge_ref_id,
        {
            "kling3_turbo_submission_started": True,
            "kling3_turbo_submission_started_at": datetime.now(timezone.utc).isoformat(),
        },
        charge_reason="kling3_turbo_create",
    )
    if not saved:
        raise RuntimeError("Kling Turbo pre-submit marker was not confirmed in billing ledger")


async def _kling3_turbo_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(KLING3_TURBO_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Kling Turbo reliable lease lost for job={job.get('job_id')}")


async def _kling3_turbo_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:kling3_turbo:{os.getpid()}:{slot}"
    print(f"[workspace_media] kling3_turbo reliable slot={slot} queue={KLING3_TURBO_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=KLING3_TURBO_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=KLING3_TURBO_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=KLING3_TURBO_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                await ack_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)
                # Keep the terminal reliable state for analytics reconciliation.
                job = None
                continue

            resume_task_id = await _kling3_turbo_resolve_task_id(job=job, state=state)
            if not resume_task_id:
                meta = await asyncio.to_thread(
                    get_wan3_charge_meta,
                    str(job.get("charge_ref_id") or ""),
                    charge_reason="kling3_turbo_create",
                )
                if isinstance(meta, dict) and (
                    meta.get("kling3_turbo_submission_started") or meta.get("kling3_turbo_manual_review_required")
                ):
                    await set_reliable_job_state(
                        queue_name=KLING3_TURBO_QUEUE_NAME, job_id=job_id,
                        updates={"terminal": "review_required", "phase": "review_required",
                                 "error_code": "provider_submission_unknown",
                                 "charge_ref_id": str(job.get("charge_ref_id") or ""),
                                 "user_id": int(job.get("user_id") or 0),
                                 "chat_id": int(job.get("chat_id") or 0)},
                        ttl_sec=30 * 24 * 3600,
                    )
                    await ack_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)
                    print(f"[workspace_media/kling3_turbo] quarantined ambiguous submission job={job_id}", flush=True)
                    job = None
                    continue

            async def _persist(task_id: str) -> None:
                await _kling3_turbo_persist_task_id(job=job, task_id=task_id)

            async def _run_job() -> bool:
                async with kling3_turbo_reliable_sem:
                    return bool(await process_tg_kling3_turbo_video_job(
                        job,
                        on_provider_task_id=_persist,
                        before_provider_submit=lambda: _kling3_turbo_mark_provider_submission_started(job),
                    ))

            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id
            heartbeat = asyncio.create_task(_kling3_turbo_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/kling3_turbo] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=KLING3_TURBO_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                    ttl_sec=30 * 24 * 3600,
                )
            acked = await ack_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)
            # Keep terminal reliable state for analytics reconciliation (30-day TTL).
            print(f"[workspace_media] kling3_turbo {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job))
                except Exception as requeue_exc:
                    print(f"[workspace_media/kling3_turbo] shutdown requeue failed: {requeue_exc}", flush=True)
            raise
        except Kling3TurboSubmissionUnknownError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            if job_id:
                while True:
                    try:
                        charge_ref_id = str((job or {}).get("charge_ref_id") or "").strip()
                        await set_reliable_job_state(
                            queue_name=KLING3_TURBO_QUEUE_NAME,
                            job_id=job_id,
                            updates={
                                "terminal": "review_required",
                                "phase": "review_required",
                                "error_code": "provider_submission_unknown",
                                "charge_ref_id": charge_ref_id,
                                "user_id": int((job or {}).get("user_id") or 0),
                                "chat_id": int((job or {}).get("chat_id") or 0),
                            },
                            ttl_sec=30 * 24 * 3600,
                        )
                        ledger_saved = await asyncio.to_thread(
                            patch_wan3_charge_meta,
                            charge_ref_id,
                            {
                                "kling3_turbo_manual_review_required": True,
                                "kling3_turbo_manual_review_at": datetime.now(timezone.utc).isoformat(),
                            },
                            charge_reason="kling3_turbo_create",
                        )
                        if not ledger_saved:
                            raise RuntimeError("Kling Turbo manual-review state was not confirmed in billing ledger")
                        await ack_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print(f"[workspace_media/kling3_turbo] review settlement retry job={job_id}: {state_exc}", flush=True)
                        await asyncio.sleep(5.0)
            print(f"[workspace_media/kling3_turbo] manual settlement required job={job_id}: {exc}", flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            print(f"[workspace_media/kling3_turbo] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)




async def _grok_persist_task_id(*, job: Dict[str, Any], task_id: str) -> None:
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    if not task or not job_id:
        raise RuntimeError("Veo 3.1 Fast Relax taskId persistence requires task_id and job_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        try:
            await set_reliable_job_state(
                queue_name=GROK_RELIABLE_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id)
            if str((state or {}).get("task_id") or "").strip() == task:
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/grok] taskId persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _grok_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(GROK_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Veo 3.1 Fast Relax reliable lease lost for job={job.get('job_id')}")


async def _grok_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:veo31_fast_relax:{os.getpid()}:{slot}"
    print(f"[workspace_media] grok reliable slot={slot} queue={GROK_RELIABLE_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=GROK_RELIABLE_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=GROK_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                acked = await ack_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job)
                if acked and job_id and terminal != "review_required":
                    await delete_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id)
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()
            phase = str((state or {}).get("phase") or "").strip().lower()
            if not resume_task_id and phase == "provider_submission_started":
                await set_reliable_job_state(
                    queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id,
                    updates={"terminal": "review_required", "phase": "review_required",
                             "error_code": "provider_submission_unknown",
                             "charge_ref_id": str(job.get("charge_ref_id") or ""),
                             "user_id": int(job.get("user_id") or 0),
                             "chat_id": int(job.get("chat_id") or 0)},
                    ttl_sec=30 * 24 * 3600,
                )
                await ack_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
                print(f"[workspace_media/veo31_fast_relax] quarantined ambiguous submission job={job_id}", flush=True)
                job = None
                continue

            async def _persist(task_id: str) -> None:
                await _grok_persist_task_id(job=job, task_id=task_id)

            async def _run_job() -> bool:
                async with grok_reliable_sem:
                    return bool(await process_tg_grok_video_job(job, on_provider_task_id=_persist))

            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id
            else:
                await set_reliable_job_state(
                    queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id,
                    updates={"phase": "provider_submission_started",
                             "charge_ref_id": str(job.get("charge_ref_id") or "")},
                    ttl_sec=30 * 24 * 3600,
                )
            heartbeat = asyncio.create_task(_grok_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/grok] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=GROK_RELIABLE_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                )
            acked = await ack_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job)
            if acked and job_id:
                await delete_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id)
            print(f"[workspace_media] veo31_fast_relax {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job))
                except Exception as requeue_exc:
                    print(f"[workspace_media/grok] shutdown requeue failed: {requeue_exc}", flush=True)
            raise
        except GrokTaskPendingError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id) if job_id else {}
            task_id = str((state or {}).get("task_id") or (job or {}).get("resume_task_id") or "").strip()
            if task_id and job:
                await requeue_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job)
                job = None
                await asyncio.sleep(2.0)
                continue
            if job_id:
                while True:
                    try:
                        await set_reliable_job_state(queue_name=GROK_RELIABLE_QUEUE_NAME, job_id=job_id,
                            updates={"terminal": "review_required", "phase": "review_required",
                                     "error_code": "provider_submission_unknown",
                                     "charge_ref_id": str((job or {}).get("charge_ref_id") or ""),
                                     "user_id": int((job or {}).get("user_id") or 0),
                                     "chat_id": int((job or {}).get("chat_id") or 0)},
                            ttl_sec=30 * 24 * 3600)
                        await ack_reliable_job(queue_name=GROK_RELIABLE_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print("[workspace_media/grok] review settlement retry job=" + job_id + ": " + str(state_exc), flush=True)
                        await asyncio.sleep(5.0)
            print("[workspace_media/grok] manual settlement required job=" + job_id + ": " + str(exc), flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            print(f"[workspace_media/grok] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)




async def _veo31_fast_relax_persist_task_id(*, job: Dict[str, Any], task_id: str) -> None:
    task = str(task_id or "").strip()
    job_id = str(job.get("job_id") or "").strip()
    if not task or not job_id:
        raise RuntimeError("Kling 3.0 Turbo taskId persistence requires task_id and job_id")
    job["resume_task_id"] = task
    job["provider_task_id"] = task
    attempt = 0
    while True:
        attempt += 1
        try:
            await set_reliable_job_state(
                queue_name=VEO31_FAST_RELAX_QUEUE_NAME,
                job_id=job_id,
                updates={"task_id": task, "phase": "provider_running"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id)
            if str((state or {}).get("task_id") or "").strip() == task:
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/veo31_fast_relax] taskId persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _veo31_fast_relax_persist_usage(
    *, job: Dict[str, Any], usage: Dict[str, Any]
) -> None:
    if not isinstance(usage, dict):
        raise RuntimeError("Veo provider usage evidence must be a mapping")
    job_id = str(job.get("job_id") or "").strip()
    task_id = str(usage.get("provider_task_id") or "").strip()
    expected_task_id = str(job.get("provider_task_id") or job.get("resume_task_id") or "").strip()
    credits = usage.get("credits_consumed")
    if not job_id or not task_id or task_id != expected_task_id:
        raise RuntimeError("Veo provider usage evidence task identity does not match the job")
    if usage.get("provider") != "kie" or usage.get("unit") != "kie_credit":
        raise RuntimeError("Veo provider usage evidence has an unsupported provider or unit")
    if isinstance(credits, bool) or not isinstance(credits, int) or credits < 0:
        raise RuntimeError("Veo provider usage credits must be a nonnegative integer")
    model = str(usage.get("model") or "").strip()
    resolution = str(usage.get("resolution") or "").strip()
    source = str(usage.get("source") or "").strip()
    observed_at = str(usage.get("observed_at") or "").strip()
    if (not model or resolution not in {"720p", "1080p"}
            or source != "kie_jobs_recordInfo" or not observed_at):
        raise RuntimeError("Veo provider usage evidence is missing its model, resolution, source or observation time")
    normalized = {
        "provider": "kie",
        "provider_task_id": task_id,
        "model": model,
        "resolution": resolution,
        "credits_consumed": credits,
        "unit": "kie_credit",
        "source": source,
        "observed_at": observed_at,
    }
    # Reuse the first durable observation timestamp on retries so the
    # downstream append-only evidence and status event remain idempotent.
    try:
        existing_state = await get_reliable_job_state(
            queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id
        )
        existing_usage = (existing_state or {}).get("provider_usage")
        if isinstance(existing_usage, dict) and all(
            existing_usage.get(key) == normalized.get(key)
            for key in ("provider", "provider_task_id", "model", "resolution",
                        "credits_consumed", "unit", "source")
        ):
            previous_observed_at = str(existing_usage.get("observed_at") or "").strip()
            if previous_observed_at:
                normalized["observed_at"] = previous_observed_at
    except Exception:
        pass
    job["provider_usage"] = normalized
    attempt = 0
    while True:
        attempt += 1
        try:
            await set_reliable_job_state(
                queue_name=VEO31_FAST_RELAX_QUEUE_NAME,
                job_id=job_id,
                updates={"provider_usage": normalized, "phase": "provider_succeeded"},
                ttl_sec=30 * 24 * 3600,
            )
            state = await get_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id)
            if (state or {}).get("provider_usage") == normalized:
                return
        except Exception as exc:
            if attempt == 1 or attempt % 12 == 0:
                print(f"[workspace_media/veo31_fast_relax] usage evidence persistence retry job={job_id}: {exc}", flush=True)
        await asyncio.sleep(min(5.0, 0.5 * attempt))


async def _veo31_fast_relax_lease_heartbeat(job: Dict[str, Any]) -> None:
    while True:
        await asyncio.sleep(float(VEO31_FAST_RELAX_RELIABLE_TOUCH_SEC))
        owned = await touch_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
        if owned is False:
            raise RuntimeError(f"Kling 3.0 Turbo reliable lease lost for job={job.get('job_id')}")


async def _veo31_fast_relax_worker_slot(slot: int) -> None:
    consumer = f"workspace_media:grok:{os.getpid()}:{slot}"
    print(f"[workspace_media] Veo reliable slot={slot} queue={VEO31_FAST_RELAX_QUEUE_NAME}", flush=True)
    while True:
        job: Optional[Dict[str, Any]] = None
        heartbeat: Optional[asyncio.Task] = None
        handler_task: Optional[asyncio.Task] = None
        try:
            job = await dequeue_reliable_job(
                queue_name=VEO31_FAST_RELAX_QUEUE_NAME,
                consumer_name=consumer,
                timeout_sec=10,
                stale_after_sec=VEO31_FAST_RELAX_RELIABLE_STALE_SEC,
            )
            if not job:
                continue
            job_id = str(job.get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id) if job_id else {}
            terminal = str((state or {}).get("terminal") or "").strip().lower()
            if terminal in {"completed", "failed", "review_required"}:
                acked = await ack_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
                has_usage = isinstance((state or {}).get("provider_usage"), dict)
                if acked and job_id and terminal != "review_required" and not has_usage:
                    await delete_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id)
                job = None
                continue

            resume_task_id = str((state or {}).get("task_id") or job.get("resume_task_id") or job.get("provider_task_id") or "").strip()

            async def _persist(task_id: str) -> None:
                await _veo31_fast_relax_persist_task_id(job=job, task_id=task_id)

            async def _persist_usage(usage: Dict[str, Any]) -> None:
                await _veo31_fast_relax_persist_usage(job=job, usage=usage)

            async def _run_job() -> bool:
                async with veo31_fast_relax_reliable_sem:
                    return bool(await process_tg_veo_relax_video_job(
                        job,
                        on_provider_task_id=_persist,
                        on_provider_usage=_persist_usage,
                    ))

            if resume_task_id:
                job["resume_task_id"] = resume_task_id
                job["provider_task_id"] = resume_task_id
            else:
                await set_reliable_job_state(
                    queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id,
                    updates={"phase": "provider_submission_started",
                             "charge_ref_id": str(job.get("charge_ref_id") or "")},
                    ttl_sec=30 * 24 * 3600,
                )
            heartbeat = asyncio.create_task(_veo31_fast_relax_lease_heartbeat(job))
            handler_task = asyncio.create_task(_run_job())
            done, _pending = await asyncio.wait(
                {handler_task, heartbeat}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat in done:
                lease_exc = heartbeat.exception()
                if lease_exc is not None:
                    if handler_task and not handler_task.done():
                        handler_task.cancel()
                        try:
                            await handler_task
                        except asyncio.CancelledError:
                            pass
                    print(f"[workspace_media/veo31_fast_relax] lease lost; old handler stopped job={job_id}", flush=True)
                    job = None
                    heartbeat = None
                    handler_task = None
                    continue

            ok = bool(await handler_task)
            handler_task = None
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
                heartbeat = None
            if job_id:
                await set_reliable_job_state(
                    queue_name=VEO31_FAST_RELAX_QUEUE_NAME,
                    job_id=job_id,
                    updates={
                        "task_id": str(job.get("resume_task_id") or resume_task_id or ""),
                        "terminal": "completed" if ok else "failed",
                        "phase": "completed" if ok else "failed",
                    },
                )
            acked = await ack_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
            final_state = await get_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id) if job_id else {}
            has_usage = isinstance((final_state or {}).get("provider_usage"), dict)
            if acked and job_id and not has_usage:
                await delete_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id)
            print(f"[workspace_media] grok {'completed' if ok else 'terminal-failed'} job={job_id}", flush=True)
            job = None
        except asyncio.CancelledError:
            if heartbeat:
                heartbeat.cancel()
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            if job:
                try:
                    await asyncio.shield(requeue_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job))
                except Exception as requeue_exc:
                    print(f"[workspace_media/veo31_fast_relax] shutdown requeue failed: {requeue_exc}", flush=True)
            raise
        except Veo31FastRelaxPendingError as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            job_id = str((job or {}).get("job_id") or "").strip()
            state = await get_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id) if job_id else {}
            task_id = str((state or {}).get("task_id") or (job or {}).get("resume_task_id") or "").strip()
            if task_id and job:
                await requeue_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
                job = None
                await asyncio.sleep(2.0)
                continue
            if job_id:
                while True:
                    try:
                        await set_reliable_job_state(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job_id=job_id,
                            updates={"terminal": "review_required", "phase": "review_required",
                                     "error_code": "provider_submission_unknown",
                                     "charge_ref_id": str((job or {}).get("charge_ref_id") or ""),
                                     "user_id": int((job or {}).get("user_id") or 0),
                                     "chat_id": int((job or {}).get("chat_id") or 0)},
                            ttl_sec=30 * 24 * 3600)
                        await ack_reliable_job(queue_name=VEO31_FAST_RELAX_QUEUE_NAME, job=job)
                        break
                    except Exception as state_exc:
                        print("[workspace_media/veo31_fast_relax] review settlement retry job=" + job_id + ": " + str(state_exc), flush=True)
                        await asyncio.sleep(5.0)
            print("[workspace_media/veo31_fast_relax] manual settlement required job=" + job_id + ": " + str(exc), flush=True)
            job = None
        except Exception as exc:
            if heartbeat:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
            if handler_task and not handler_task.done():
                handler_task.cancel()
                try:
                    await handler_task
                except asyncio.CancelledError:
                    pass
            print(f"[workspace_media/veo31_fast_relax] retryable job={job.get('job_id') if job else None}: {exc}", flush=True)
            await asyncio.sleep(2.0)




async def main() -> None:
    assert_wan3_queue_isolated(WAN3_QUEUE_NAME)
    print(
        f"[workspace_media] worker started "
        f"media_queue={WORKSPACE_MEDIA_QUEUE_NAME} "
        f"music_queue={WORKSPACE_MUSIC_QUEUE_NAME} "
        f"veo_relax_queue={WORKSPACE_VEO_RELAX_QUEUE_NAME} "
        f"grok15_queue={WORKSPACE_GROK15_QUEUE_NAME} " f"grok_reliable_queue={GROK_RELIABLE_QUEUE_NAME} "
        f"tg_tts_queue={TG_TTS_QUEUE_NAME} seedance25_queue={SEEDANCE25_QUEUE_NAME} wan3_queue={WAN3_QUEUE_NAME} "
        f"video={VIDEO_CONCURRENCY} omni={OMNI_CONCURRENCY} "
        f"veo_relax={VEO_RELAX_CONCURRENCY} grok15={GROK15_CONCURRENCY} "
        f"music={MUSIC_CONCURRENCY} tts={TTS_CONCURRENCY} tg_tts={TG_TTS_CONCURRENCY} wan3={WAN3_CONCURRENCY}",
        flush=True,
    )
    media_promotes_delayed = WORKSPACE_VEO_RELAX_QUEUE_NAME == WORKSPACE_MEDIA_QUEUE_NAME
    consumers = [
        asyncio.create_task(_consume_queue(WORKSPACE_MEDIA_QUEUE_NAME, "media", promote_delayed=media_promotes_delayed)),
    ]
    if WORKSPACE_VEO_RELAX_QUEUE_NAME != WORKSPACE_MEDIA_QUEUE_NAME:
        consumers.append(asyncio.create_task(_consume_queue(WORKSPACE_VEO_RELAX_QUEUE_NAME, "veo_relax", promote_delayed=True)))
    else:
        print(
            "[workspace_media] WARNING: WORKSPACE_VEO_RELAX_QUEUE_NAME equals WORKSPACE_MEDIA_QUEUE_NAME; "
            "Veo Relax jobs will share the regular media queue.",
            flush=True,
        )
    if WORKSPACE_GROK15_QUEUE_NAME not in {WORKSPACE_MEDIA_QUEUE_NAME, WORKSPACE_VEO_RELAX_QUEUE_NAME}:
        consumers.append(asyncio.create_task(_consume_queue(WORKSPACE_GROK15_QUEUE_NAME, "grok15")))
    else:
        print(
            "[workspace_media] WARNING: WORKSPACE_GROK15_QUEUE_NAME overlaps another queue; "
            "Grok 1.5 jobs will not have a fully separate Redis queue.",
            flush=True,
        )
    if TG_TTS_QUEUE_NAME not in {WORKSPACE_MEDIA_QUEUE_NAME, WORKSPACE_VEO_RELAX_QUEUE_NAME, WORKSPACE_GROK15_QUEUE_NAME}:
        consumers.append(asyncio.create_task(_consume_queue(TG_TTS_QUEUE_NAME, "tg_tts")))
    else:
        print(
            "[workspace_media] WARNING: TG_TTS_QUEUE_NAME overlaps another queue; "
            "Telegram TTS jobs will share an existing Redis queue.",
            flush=True,
        )
    # HappyWan must be explicitly opted in so a normal Production deploy never
    # starts a consumer against the Production Redis instance by default.
    from happywan_config import happywan_worker_startup_allowed
    if happywan_worker_startup_allowed():
        from happywan_worker import run_happywan_worker
        consumers.append(asyncio.create_task(run_happywan_worker()))
    else:
        print(
            "[workspace_media] HappyWan worker disabled; requires explicit staging or Production mode, confirmation, and exact Supabase/Redis host allowlists.",
            flush=True,
        )
    # Wan 3.0 has a separate reliable queue and semaphore, but stays inside
    # this existing worker process. It never consumes regular video/Seedance slots.
    for slot in range(1, WAN3_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_wan3_worker_slot(slot)))
    reserved_seedance_queues = wan3_reserved_queues()
    seedance_conflicts = [
        label for label, value in reserved_seedance_queues.items()
        if label != "SEEDANCE25_QUEUE_NAME" and value == SEEDANCE25_QUEUE_NAME
    ]
    if SEEDANCE25_QUEUE_NAME == WAN3_QUEUE_NAME or seedance_conflicts:
        raise RuntimeError(
            "SEEDANCE25_QUEUE_NAME must be isolated from other queues: "
            + ", ".join(seedance_conflicts or ["WAN3_QUEUE_NAME"])
        )
    for slot in range(1, SEEDANCE25_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_seedance25_worker_slot(slot)))
    reserved_kling_queues = wan3_reserved_queues()
    kling_conflicts = [label for label, value in reserved_kling_queues.items() if label != "KLING3_KIE_QUEUE_NAME" and value == KLING3_KIE_QUEUE_NAME]
    if kling_conflicts or KLING3_KIE_QUEUE_NAME in {SEEDANCE25_QUEUE_NAME, WAN3_QUEUE_NAME}:
        raise RuntimeError("KLING3_KIE_QUEUE_NAME must be isolated from other queues: " + ", ".join(kling_conflicts or ["Seedance/Wan queue overlap"]))
    for slot in range(1, KLING3_KIE_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_kling3_kie_worker_slot(slot)))
    reserved_music_queues = wan3_reserved_queues()
    music_conflicts = [label for label, value in reserved_music_queues.items() if label != "WORKSPACE_MUSIC_QUEUE_NAME" and value == WORKSPACE_MUSIC_QUEUE_NAME]
    if music_conflicts or WORKSPACE_MUSIC_QUEUE_NAME in {SEEDANCE25_QUEUE_NAME, WAN3_QUEUE_NAME, KLING3_KIE_QUEUE_NAME}:
        raise RuntimeError("WORKSPACE_MUSIC_QUEUE_NAME must be isolated from other queues: " + ", ".join(music_conflicts or ["media queue overlap"]))
    for slot in range(1, WORKSPACE_MUSIC_RELIABLE_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_workspace_music_worker_slot(slot)))
    reserved_turbo_queues = wan3_reserved_queues()
    turbo_conflicts = [label for label, value in reserved_turbo_queues.items() if label != "KLING3_TURBO_QUEUE_NAME" and value == KLING3_TURBO_QUEUE_NAME]
    if turbo_conflicts or KLING3_TURBO_QUEUE_NAME in {SEEDANCE25_QUEUE_NAME, WAN3_QUEUE_NAME, KLING3_KIE_QUEUE_NAME, WORKSPACE_MUSIC_QUEUE_NAME}:
        raise RuntimeError("KLING3_TURBO_QUEUE_NAME must be isolated from other queues: " + ", ".join(turbo_conflicts or ["queue overlap"]))
    for slot in range(1, KLING3_TURBO_RELIABLE_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_kling3_turbo_worker_slot(slot)))
    reserved_grok_queues = wan3_reserved_queues()
    grok_conflicts = [label for label, value in reserved_grok_queues.items() if label != "GROK_RELIABLE_QUEUE_NAME" and value == GROK_RELIABLE_QUEUE_NAME]
    if grok_conflicts or GROK_RELIABLE_QUEUE_NAME in {SEEDANCE25_QUEUE_NAME, WAN3_QUEUE_NAME, KLING3_KIE_QUEUE_NAME, WORKSPACE_MUSIC_QUEUE_NAME, KLING3_TURBO_QUEUE_NAME}:
        raise RuntimeError("GROK_RELIABLE_QUEUE_NAME must be isolated: " + ", ".join(grok_conflicts or ["queue overlap"]))
    for slot in range(1, GROK_RELIABLE_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_grok_worker_slot(slot)))
    reserved_veo_queues = wan3_reserved_queues()
    veo_conflicts = [label for label, value in reserved_veo_queues.items() if label != "VEO31_FAST_RELAX_QUEUE_NAME" and value == VEO31_FAST_RELAX_QUEUE_NAME]
    if veo_conflicts or VEO31_FAST_RELAX_QUEUE_NAME in {SEEDANCE25_QUEUE_NAME, WAN3_QUEUE_NAME, KLING3_KIE_QUEUE_NAME, WORKSPACE_MUSIC_QUEUE_NAME, KLING3_TURBO_QUEUE_NAME, GROK_RELIABLE_QUEUE_NAME}:
        raise RuntimeError("VEO31_FAST_RELAX_QUEUE_NAME must be isolated: " + ", ".join(veo_conflicts or ["queue overlap"]))
    for slot in range(1, VEO31_FAST_RELAX_RELIABLE_CONCURRENCY + 1):
        consumers.append(asyncio.create_task(_veo31_fast_relax_worker_slot(slot)))
    # Reconcile the only cross-system uncertainty: charge committed in Supabase
    # while the Redis enqueue response was lost/unavailable. No extra worker is
    # created; this lightweight loop runs inside the existing media process.
    consumers.append(asyncio.create_task(_wan3_refund_reconciler_loop()))
    from app.services.trend_model_consumer import run_model_group
    consumers.append(asyncio.create_task(run_model_group('wan3', ['wan3'], wan3_sem, WAN3_CONCURRENCY)))
    # Same existing Render worker; separate durable DB queue and global KIE cap.
    from app.services.kling4_service import run_worker as run_kling4_worker
    consumers.append(asyncio.create_task(run_kling4_worker()))
    await asyncio.gather(*consumers)


if __name__ == "__main__":
    from app.services.supabase_fallback import supabase_connection_fallback

    with supabase_connection_fallback(
        os.getenv("SUPABASE_URL", ""),
        os.getenv("SITEMEDIA_SUPABASE_FALLBACK_URL", ""),
        worker="workspace_media",
    ):
        asyncio.run(main())
