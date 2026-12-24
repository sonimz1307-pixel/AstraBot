"""Native Trends Worker loop with an isolated fixture-only provider."""
import asyncio
import logging
import os
from contextlib import suppress
from types import SimpleNamespace

from workshop_cloud_queue import FIXTURES, claim, finish

logging.basicConfig(level=logging.INFO)
LOG = logging.getLogger("workshop-cloud-e2e")
LEASE_SECONDS = 60
POLL_SECONDS = 15

def blocked(*args, **kwargs):
    raise RuntimeError("External provider and financial calls disabled")

def complete(run_id, *, generation_id, **unused):
    buyer = next(uid for uid, (fixture_id, _) in FIXTURES.items() if fixture_id == generation_id)
    finish({"id":run_id, "buyer_user_id":buyer})
    LOG.info("Synthetic fixture completed")

finance = SimpleNamespace(worker_state=lambda: {"shared_workers_enabled": False},
                          claim_run=lambda **unused: claim(), complete_run=complete,
                          release_rewards=lambda **unused: 0, heartbeat=blocked)

assets = SimpleNamespace(reconcile_uploads=lambda **unused: None)
_version = lambda run: {}
ensure_history = lambda run, version: {"status": "completed", "storage_path": "verified-staging-fixture"}
_task_conflict = lambda run, history: False
get_model = lambda key: {"type": "video"}
recipe_from_version = lambda version: {"model_key": "fixture"}
generation_id_for_run = lambda run: FIXTURES[run["buyer_user_id"]][0]
execute_run = blocked

async def reconcile_completed(*args, **kwargs):
    return None

async def _finish(run: dict, version: dict, history: dict) -> None:
    if _task_conflict(run, history):
        raise RuntimeError('TREND_PROVIDER_TASK_CONFLICT')
    spec = get_model(recipe_from_version(version)["model_key"])
    media_type = "image" if spec["type"] == "photo" else "video"
    result = {"type": media_type, "generation_id": generation_id_for_run(run),
              "history_url": "/api/workspace/image/history/" + generation_id_for_run(run) if media_type == "image" else "/api/workspace/history/" + generation_id_for_run(run)}
    if media_type == "image":
        result["image_url"] = history.get("image_url") or history.get("download_url")
    preview_id = None
    if run.get("is_test"):
        preview = await asyncio.to_thread(assets.persist_generated_preview, trend_id=run["trend_id"], version_id=run["trend_version_id"],
            generation_id=generation_id_for_run(run), creator_id=int(run["creator_id"]), result_type=media_type)
        preview_id = preview["id"]
    await asyncio.to_thread(finance.complete_run, run["id"], generation_id=generation_id_for_run(run), result=result, result_asset_id=preview_id)

async def _heartbeat(run_id: str, worker_id: str) -> None:
    while True:
        await asyncio.sleep(LEASE_SECONDS // 3)
        # Failure cancels the old processor before another process can reclaim.
        await asyncio.to_thread(finance.heartbeat, run_id, worker_id, lease_seconds=LEASE_SECONDS)

async def process_claimed(run: dict, worker_id: str, *, defer_settlement: bool = False) -> None:
    async def completed(version: dict, history: dict) -> None:
        if defer_settlement:
            await asyncio.to_thread(finance.mark_reconciliation, run['id'], worker_id, reason='result_ready')
        else:
            await _finish(run, version, history)

    version = await asyncio.to_thread(_version, run)
    history = await asyncio.to_thread(ensure_history, run, version)
    if _task_conflict(run, history):
        await asyncio.to_thread(finance.mark_reconciliation, run['id'], worker_id, reason='provider_task_conflict')
        return
    if history.get("status") == "completed" and history.get("storage_path"):
        await completed(version, history)
        return
    if video_needs_archiving(history, version):
        await asyncio.to_thread(video_archive.enqueue, generation_id_for_run(run), int(run["buyer_user_id"]), history["provider_video_url"],
            "archive_too_large" if history.get("error_code") == "archive_too_large" else "archive_pending")
        await asyncio.to_thread(finance.mark_reconciliation, run["id"], worker_id, reason="video_archive_pending")
        return
    known_task = str((run.get("generation_metadata") or {}).get("provider_task_id") or history.get("provider_task_id") or history.get("task_id") or "")
    try:
        reference_urls = await asyncio.to_thread(_reference_urls, run, version)
        build_job(run, version, reference_urls)  # deterministic validation before submission
    except Exception:
        if known_task:
            await asyncio.to_thread(finance.retry_run, run["id"], worker_id, reason="reference_access_retry")
        else:
            # No external worker was called, so a full original debit refund is safe.
            await asyncio.to_thread(finance.refund_run, run["id"], reason="input_preparation_failed", worker_id=worker_id)
        return
    if known_task:
        run = {**run, "generation_metadata": {**(run.get("generation_metadata") or {}), "provider_task_id": known_task}}
    else:
        await asyncio.to_thread(finance.mark_submitting, run["id"], worker_id)

    async def persist_task(task_id: str) -> None:
        await asyncio.to_thread(finance.mark_dispatched, run["id"], worker_id, generation_id_for_run(run),
            metadata={"provider_task_id": task_id, "source": "trend_marketplace", "model_key": recipe_from_version(version)["model_key"]})

    try:
        history = await execute_run(run, version, reference_urls, on_task_id=persist_task)
        await completed(version, history)
    except TrendGenerationFailed:
        await asyncio.to_thread(finance.refund_run, run["id"], reason="provider_terminal_failure", worker_id=worker_id)
    except TrendGenerationArchiving:
        await asyncio.to_thread(finance.mark_reconciliation, run["id"], worker_id, reason="video_archive_pending")
    except TrendGenerationPending:
        await asyncio.to_thread(finance.retry_run, run["id"], worker_id, reason="provider_poll_retry")
    except TrendGenerationUncertain:
        await asyncio.to_thread(finance.mark_reconciliation, run["id"], worker_id, reason="provider_submission_unknown")
    except Exception:
        # This includes output archival/settlement failures after success. Never
        # refund a completed provider generation or repeat its submission.
        current = await asyncio.to_thread(get_history, run, version)
        if current.get("provider_task_id") or current.get("task_id") or known_task:
            await asyncio.to_thread(finance.retry_run, run["id"], worker_id, reason="result_settlement_retry")
        else:
            await asyncio.to_thread(finance.mark_reconciliation, run["id"], worker_id, reason="result_settlement_reconciliation")

async def _with_lease(run: dict, worker_id: str, *, defer_settlement: bool = False) -> None:
    operation = asyncio.create_task(process_claimed(run, worker_id, defer_settlement=defer_settlement))
    heartbeat = asyncio.create_task(_heartbeat(run["id"], worker_id))
    try:
        done, _ = await asyncio.wait({operation, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
    finally:
        for task in (operation, heartbeat):
            task.cancel()
        for task in (operation, heartbeat):
            with suppress(asyncio.CancelledError):
                await task

async def _trend_loop(worker_id: str, *, once: bool = False) -> None:
    last_mode = None
    while True:
        try:
            state = await asyncio.to_thread(finance.worker_state)
            shared = state.get('shared_workers_enabled') is True
            if shared != last_mode:
                LOG.warning('Trend execution mode: %s', 'model_workers (maintenance only here)' if shared else 'legacy (awaiting SQL cutover)')
                last_mode = shared
            try:
                await asyncio.to_thread(assets.reconcile_uploads, limit=2)
            except Exception as exc:
                LOG.warning("Upload recovery deferred: %s", type(exc).__name__)
            await reconcile_completed(worker_id, execute_recovered=not shared)
            await asyncio.to_thread(finance.release_rewards, limit=100)
            run = None if shared else await asyncio.to_thread(finance.claim_run, worker_id=worker_id, lease_seconds=LEASE_SECONDS)
            if run:
                await _with_lease(run, worker_id)
            elif not once:
                await asyncio.sleep(POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.error("Trend worker iteration deferred: %s", type(exc).__name__)
            if not once:
                await asyncio.sleep(POLL_SECONDS)
            else:
                raise
        if once:
            return

if __name__ == "__main__":
    if not os.environ.get("NABEX_QA_QUEUE_PASSWORD"):
        raise RuntimeError("Isolated staging role is required")
    asyncio.run(_trend_loop("workshop-cloud-e2e"))
