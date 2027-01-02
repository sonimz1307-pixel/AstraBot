import asyncio
import os
import time
import traceback
from typing import Any, Dict

from app.services.checkout_options import log_checkout_configuration
from app.services.supabase_fallback import supabase_connection_fallback
from main import process_telegram_update
from tg_update_queue import (
    ack_tg_update_job,
    dequeue_tg_update_job,
    fail_tg_update_job,
    heartbeat_tg_update_job,
    requeue_stale_tg_updates,
)
from telegram_http_client import telegram_http_pool
from telegram_update_metrics import format_worker_update_timing, telegram_update_kind


TG_UPDATE_QUEUE_NAME = (os.getenv("TG_UPDATE_QUEUE_NAME", "tg_update") or "tg_update").strip()
TG_UPDATE_WORKER_SLEEP_SEC = float(os.getenv("TG_UPDATE_WORKER_SLEEP_SEC", "1") or "1")
TG_UPDATE_WARN_DELAY_SEC = float(os.getenv("TG_UPDATE_WARN_DELAY_SEC", "10") or "10")
TG_UPDATE_DEQUEUE_TIMEOUT_SEC = float(os.getenv("TG_UPDATE_DEQUEUE_TIMEOUT_SEC", "5") or "5")
TG_UPDATE_HEARTBEAT_SEC = float(os.getenv("TG_UPDATE_HEARTBEAT_SEC", "30") or "30")
TG_UPDATE_PROCESSING_TIMEOUT_SEC = float(os.getenv("TG_UPDATE_PROCESSING_TIMEOUT_SEC", "1800") or "1800")
TG_UPDATE_RECOVERY_INTERVAL_SEC = float(os.getenv("TG_UPDATE_RECOVERY_INTERVAL_SEC", "60") or "60")
TG_UPDATE_MAX_ATTEMPTS = max(1, int(os.getenv("TG_UPDATE_MAX_ATTEMPTS", "3") or "3"))


async def _heartbeat_loop(job_id: str, lease_owner: str, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(5.0, TG_UPDATE_HEARTBEAT_SEC))
        except asyncio.TimeoutError:
            try:
                owned = await heartbeat_tg_update_job(job_id, queue_name=TG_UPDATE_QUEUE_NAME, lease_owner=lease_owner)
                if not owned:
                    print("[tg_update_worker] lease lost during heartbeat", flush=True)
                    return
            except Exception as exc:
                print(f"[tg_update_worker] heartbeat error job_id={job_id}: {exc!r}", flush=True)


async def _handle_job(job: Dict[str, Any]) -> None:
    update = job.get("update")
    if not isinstance(update, dict):
        print(f"[tg_update_worker] skip bad job job_id={job.get('job_id')}", flush=True)
        return

    attempt = int(job.get("_attempt") or 1)
    await process_telegram_update(update, notify_draft_error=attempt >= TG_UPDATE_MAX_ATTEMPTS)


async def _recover_if_needed(last_recovery_ts: float) -> float:
    now_ts = time.time()
    if now_ts - last_recovery_ts < TG_UPDATE_RECOVERY_INTERVAL_SEC:
        return last_recovery_ts

    try:
        stats = await requeue_stale_tg_updates(
            stale_after_sec=TG_UPDATE_PROCESSING_TIMEOUT_SEC,
            max_attempts=TG_UPDATE_MAX_ATTEMPTS,
            queue_name=TG_UPDATE_QUEUE_NAME,
        )
        if stats.get("requeued") or stats.get("dead"):
            print(f"[tg_update_worker] recovered stale processing jobs: {stats}", flush=True)
    except Exception as exc:
        print(f"[tg_update_worker] stale recovery error: {exc!r}", flush=True)
        traceback.print_exc()

    return now_ts


async def main_loop(intake=None) -> None:
    from worker_intake import WorkerIntake

    intake = intake if intake is not None else WorkerIntake()
    log_checkout_configuration()
    print(
        f"[tg_update_worker] started queue={TG_UPDATE_QUEUE_NAME} "
        f"max_attempts={TG_UPDATE_MAX_ATTEMPTS} processing_timeout={TG_UPDATE_PROCESSING_TIMEOUT_SEC}s",
        flush=True,
    )

    last_recovery_ts = 0.0

    async for _ in intake.cycles("redis:telegram_updates"):
        try:
            last_recovery_ts = await _recover_if_needed(last_recovery_ts)
            if not intake.open.is_set():
                continue

            job = await dequeue_tg_update_job(
                timeout_sec=TG_UPDATE_DEQUEUE_TIMEOUT_SEC,
                queue_name=TG_UPDATE_QUEUE_NAME,
            )
            if not job:
                continue

            job_id = str(job.get("_queue_job_id") or job.get("job_id") or "")
            lease_owner = str(job.get("_lease_owner") or "")
            stop_heartbeat = asyncio.Event()
            heartbeat_task = asyncio.create_task(_heartbeat_loop(job_id, lease_owner, stop_heartbeat)) if job_id and lease_owner else None

            update = job.get("update")
            update_kind = telegram_update_kind(update)
            try:
                received_ts = float(job.get("received_ts") or 0)
                received_age_ms = (
                    max(0.0, (time.time() - received_ts) * 1000.0)
                    if received_ts
                    else None
                )
            except (TypeError, ValueError):
                received_age_ms = None

            attempt = int(job.get("_attempt") or 1)
            processing_started = time.perf_counter()
            handler_ms = None
            finalize_ms = None
            outcome = "interrupted"
            try:
                handler_started = time.perf_counter()
                try:
                    await _handle_job(job)
                    handler_ms = (time.perf_counter() - handler_started) * 1000.0

                    finalize_started = time.perf_counter()
                    acked = bool(job_id and lease_owner) and await ack_tg_update_job(
                        job_id, queue_name=TG_UPDATE_QUEUE_NAME, lease_owner=lease_owner,
                    )
                    finalize_ms = (time.perf_counter() - finalize_started) * 1000.0
                    outcome = "success" if acked else "error"
                    if not acked:
                        print("[tg_update_worker] ACK refused: lease lost", flush=True)
                except asyncio.CancelledError:
                    if handler_ms is None:
                        handler_ms = (time.perf_counter() - handler_started) * 1000.0
                    outcome = "cancelled"
                    raise
                except Exception as exc:
                    if handler_ms is None:
                        handler_ms = (time.perf_counter() - handler_started) * 1000.0
                    print(f"[tg_update_worker] job error job_id={job_id}: {exc!r}", flush=True)
                    traceback.print_exc()
                    if job_id:
                        finalize_started = time.perf_counter()
                        try:
                            action = await fail_tg_update_job(
                                job,
                                error=repr(exc),
                                max_attempts=TG_UPDATE_MAX_ATTEMPTS,
                                queue_name=TG_UPDATE_QUEUE_NAME,
                            )
                            finalize_ms = (time.perf_counter() - finalize_started) * 1000.0
                            outcome = action if action in ("retry", "dead") else "error"
                            print(f"[tg_update_worker] job_id={job_id} action={action}", flush=True)
                        except Exception:
                            finalize_ms = (time.perf_counter() - finalize_started) * 1000.0
                            outcome = "finalize_error"
                            raise
                    else:
                        outcome = "error"
            finally:
                if outcome == "interrupted":
                    outcome = "error"
                total_ms = (time.perf_counter() - processing_started) * 1000.0
                age_slow = (
                    received_age_ms is not None
                    and received_age_ms >= TG_UPDATE_WARN_DELAY_SEC * 1000.0
                )
                print(
                    format_worker_update_timing(
                        update_kind=update_kind,
                        received_age_ms=received_age_ms,
                        handler_ms=handler_ms,
                        finalize_ms=finalize_ms,
                        total_ms=total_ms,
                        attempt=attempt,
                        outcome=outcome,
                        age_slow=age_slow,
                    ),
                    flush=True,
                )
                stop_heartbeat.set()
                if heartbeat_task:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass

        except Exception as exc:
            print(f"[tg_update_worker] loop error: {exc!r}", flush=True)
            traceback.print_exc()
            await asyncio.sleep(TG_UPDATE_WORKER_SLEEP_SEC)


async def _run_consumers(intake) -> None:
    async with telegram_http_pool():
        if os.getenv("PARTNER_EVENTS_OWNER", "chat").strip() != "telegram":
            await main_loop(intake)
            return
        from worker_chat import _partner_events_worker_slot, _partner_token_refund_audit_loop

        required = ("TBANK_TERMINAL_KEY", "TBANK_TERMINAL_PASSWORD",
                    "YOOKASSA_SHOP_ID", "YOOKASSA_SECRET_KEY",
                    "YOOKASSA_NEW_SHOP_ID", "YOOKASSA_NEW_SECRET_KEY")
        if not all(os.getenv(name, "").strip() for name in required):
            print("[partner_worker] provider configuration incomplete; partner consumer stopped", flush=True)
            await main_loop(intake)
            return
        from app.services.partner_queue_health import report_once
        print("[partner_worker] owner=telegram", flush=True)
        await asyncio.gather(main_loop(intake), report_once(), _partner_events_worker_slot(0, intake),
                             _partner_token_refund_audit_loop())


async def run_worker() -> None:
    from worker_intake import WorkerIntake

    intake = WorkerIntake()
    await asyncio.gather(_run_consumers(intake), intake.serve("telegram"), intake.watch_pending())


if __name__ == "__main__":
    with supabase_connection_fallback(
        os.getenv("SUPABASE_URL", ""),
        os.getenv("TG_UPDATE_SUPABASE_FALLBACK_URL", ""),
        worker="tg_update",
    ):
        asyncio.run(run_worker())
