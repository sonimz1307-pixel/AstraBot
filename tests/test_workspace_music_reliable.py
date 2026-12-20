import ast
import os
import pathlib
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from uuid import uuid4

os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/15")

from app.routers import web_workspace_api as ww
from queue_redis import delete_reliable_job_state, get_reliable_job_state
import worker_workspace_media as worker


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _calls(node):
    return {
        item.func.id for item in ast.walk(node)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
    }


class WorkspaceMusicReliableWorkerTests(unittest.IsolatedAsyncioTestCase):
    def test_workspace_media_worker_starts_dedicated_music_consumer(self):
        tree = _tree("worker_workspace_media.py")
        main = _function(tree, "main")
        main_names = {
            item.id for item in ast.walk(main) if isinstance(item, ast.Name)
        }
        self.assertIn("_workspace_music_worker_slot", main_names)
        slot = _function(tree, "_workspace_music_worker_slot")
        calls = _calls(slot)
        for required in ("dequeue_reliable_job", "ack_reliable_job",
                         "set_reliable_job_state", "process_workspace_music_job"):
            self.assertIn(required, calls)

    def test_ambiguous_music_submission_is_quarantined_before_retry(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertIn('"phase": "provider_submission_started"', source)
        self.assertIn('phase == "provider_submission_started"', source)
        self.assertIn('"terminal": "review_required"', source)
        self.assertIn('"error_code": "provider_submission_unknown"', source)

    def test_music_task_id_state_contains_backend_and_is_verified(self):
        tree = _tree("worker_workspace_media.py")
        persist = _function(tree, "_workspace_music_persist_task_id")
        calls = _calls(persist)
        self.assertIn("set_reliable_job_state", calls)
        self.assertIn("get_reliable_job_state", calls)
        self.assertIn("touch_reliable_job", _calls(_function(tree, "_workspace_music_lease_heartbeat")))

    def test_music_route_uses_reliable_queue_and_uuid_charge_ref(self):
        source = (ROOT / "app/routers/web_workspace_api.py").read_text(encoding="utf-8")
        self.assertIn('ref_id = str(uuid4()) if cost > 0 else ""', source)
        self.assertIn("queue_name = WORKSPACE_MUSIC_QUEUE_NAME", source)
        self.assertIn("await _workspace_music_enqueue_with_recovery(", source)
        self.assertIn("await enqueue_reliable_job(", source)

    def test_seedance_route_never_refunds_after_confirmed_enqueue(self):
        source = (ROOT / "app/routers/web_workspace_api.py").read_text(encoding="utf-8")
        self.assertIn("seedance25_enqueue_confirmed = True", source)
        self.assertIn('if provider == "seedance25" and seedance25_enqueue_confirmed:', source)
        self.assertIn('elif provider == "seedance25" and seedance25_recovery_pending:', source)

    async def test_ambiguous_enqueue_keeps_charge_and_never_refunds(self):
        job = {"job_id": "music-ambiguous-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("receipt unverifiable"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=None)), \
             patch.object(ww, "_update_workspace_music_generation") as update, \
             patch.object(ww, "add_tokens") as refund:
            with self.assertRaises(HTTPException) as raised:
                await ww._workspace_music_enqueue_with_recovery(
                    job=job, generation_id="generation-ambiguous", user_id=123,
                    cost=4, charge_reason="music_charge", charge_ref_id="charge-ambiguous",
                )
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("не отправляй запрос повторно", raised.exception.detail)
        update.assert_called_once()
        refund.assert_not_called()

    async def test_confirmed_stream_entry_is_success_without_refund(self):
        job = {"job_id": "music-confirmed-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("lost reply"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=True)), \
             patch.object(ww, "add_tokens") as refund:
            await ww._workspace_music_enqueue_with_recovery(
                job=job, generation_id="generation-confirmed", user_id=123,
                cost=4, charge_reason="music_charge", charge_ref_id="charge-confirmed",
            )
        refund.assert_not_called()

    async def test_refund_only_after_redis_proves_no_enqueue(self):
        job = {"job_id": "music-not-enqueued-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("no receipt"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch.object(ww, "ledger_ref_exists", side_effect=[True, False, True]), \
             patch.object(ww, "add_tokens") as refund, \
             patch.object(ww, "_mark_workspace_music_failed") as failed:
            with self.assertRaises(HTTPException) as raised:
                await ww._workspace_music_enqueue_with_recovery(
                    job=job, generation_id="generation-not-enqueued", user_id=123,
                    cost=4, charge_reason="music_charge", charge_ref_id="charge-not-enqueued",
                )
        self.assertEqual(raised.exception.status_code, 503)
        refund.assert_called_once()
        failed.assert_called_once()

    async def test_seedance_ambiguous_enqueue_never_refunds(self):
        job = {"job_id": "seedance-ambiguous-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("receipt unverifiable"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=None)), \
             patch.object(ww, "_update_workspace_generation") as update, \
             patch.object(ww, "_workspace_seedance25_refund_once", new=AsyncMock()) as refund:
            with self.assertRaises(HTTPException) as raised:
                await ww._workspace_seedance25_enqueue_with_recovery(
                    job=job, generation_id="seedance-generation-1", user_id=123,
                    tokens=4, refund_reason="seedance25_video_refund", charge_ref_id=str(uuid4()),
                )
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("не запускай задачу повторно", raised.exception.detail)
        update.assert_called_once()
        refund.assert_not_awaited()

    async def test_seedance_live_stream_proof_is_success_without_refund(self):
        job = {"job_id": "seedance-confirmed-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("lost reply"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=True)), \
             patch.object(ww, "_workspace_seedance25_refund_once", new=AsyncMock()) as refund:
            await ww._workspace_seedance25_enqueue_with_recovery(
                job=job, generation_id="seedance-generation-2", user_id=123,
                tokens=4, refund_reason="seedance25_video_refund", charge_ref_id=str(uuid4()),
            )
        refund.assert_not_awaited()

    async def test_seedance_refunds_only_after_negative_enqueue_proof(self):
        job = {"job_id": "seedance-not-enqueued-1"}
        with patch.object(ww, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("no receipt"))), \
             patch.object(ww, "reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch.object(ww, "_workspace_seedance25_refund_once", new=AsyncMock()) as refund, \
             patch.object(ww, "_mark_workspace_generation_failed") as failed:
            with self.assertRaises(HTTPException) as raised:
                await ww._workspace_seedance25_enqueue_with_recovery(
                    job=job, generation_id="seedance-generation-3", user_id=123,
                    tokens=4, refund_reason="seedance25_video_refund", charge_ref_id=str(uuid4()),
                )
        self.assertEqual(raised.exception.status_code, 503)
        refund.assert_awaited_once()
        failed.assert_called_once()


class WorkspaceMusicProcessorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.payload = ww.MusicGenerateIn(
            ai="suno", backend="sunoapi", mode="idea", idea_text="Ambient cinematic piano"
        )

    async def test_suno_recovery_polls_existing_task_without_create(self):
        done = {"data": {"status": "SUCCESS"}}
        with patch.object(ww, "_workspace_sunoapi_generate_task", new=AsyncMock()) as create, \
             patch.object(ww, "_workspace_sunoapi_poll_task", new=AsyncMock(return_value=done)), \
             patch.object(ww, "_workspace_sunoapi_extract_tracks", return_value=[{
                 "id": "track-1", "audio_url": "https://cdn.example/track.mp3"
             }]):
            result = await ww._run_workspace_music_provider(
                self.payload, "suno", "sunoapi", resume_task_id="suno-task-existing"
            )
        self.assertEqual(result["provider_task_id"], "suno-task-existing")
        create.assert_not_awaited()

    async def test_suno_poll_timeout_preserves_known_task_for_retry(self):
        with patch.object(
            ww, "_workspace_sunoapi_poll_task",
            new=AsyncMock(side_effect=TimeoutError("poll timeout")),
        ), patch.object(ww, "_workspace_sunoapi_generate_task", new=AsyncMock()) as create:
            with self.assertRaises(ww.WorkspaceMusicTaskPendingError) as caught:
                await ww._run_workspace_music_provider(
                    self.payload, "suno", "sunoapi", resume_task_id="suno-task-pending"
                )
        self.assertEqual(caught.exception.task_id, "suno-task-pending")
        self.assertEqual(caught.exception.backend, "sunoapi")
        create.assert_not_awaited()

    async def test_unknown_create_outcome_does_not_fallback_or_refund(self):
        with patch.object(
            ww, "_run_workspace_music_provider",
            new=AsyncMock(side_effect=ww.WorkspaceMusicSubmissionUnknownError("connection reset")),
        ) as provider, patch.object(ww, "_update_workspace_music_generation"), \
             patch.object(ww, "add_tokens") as refund:
            with self.assertRaises(ww.WorkspaceMusicSubmissionUnknownError):
                await ww._run_workspace_music_job(
                    generation_id="generation-1",
                    user_id=123,
                    payload=ww.MusicGenerateIn(ai="suno", backend="auto", idea_text="test"),
                    charge_tokens=2,
                    charge_ref_id=str(uuid4()),
                )
        provider.assert_awaited_once()
        refund.assert_not_called()

    async def test_pending_known_task_does_not_start_fallback_provider(self):
        pending = ww.WorkspaceMusicTaskPendingError(
            "still processing", task_id="suno-task-1", backend="sunoapi"
        )
        with patch.object(ww, "_run_workspace_music_provider", new=AsyncMock(side_effect=pending)) as provider, \
             patch.object(ww, "_update_workspace_music_generation"), patch.object(ww, "add_tokens") as refund:
            with self.assertRaises(ww.WorkspaceMusicTaskPendingError):
                await ww._run_workspace_music_job(
                    generation_id="generation-2",
                    user_id=123,
                    payload=ww.MusicGenerateIn(ai="suno", backend="auto", idea_text="test"),
                    charge_tokens=2,
                    charge_ref_id=str(uuid4()),
                    resume_task_id="suno-task-1",
                    resume_backend="sunoapi",
                )
        provider.assert_awaited_once()
        refund.assert_not_called()

    async def test_redis_persists_task_id_and_backend_for_recovery(self):
        queue_name = f"workspace_music_test_{uuid4().hex}"
        job_id = f"music_job_{uuid4().hex}"
        task_id = f"suno_{uuid4().hex}"
        job = {"job_id": job_id}
        try:
            with patch.object(worker, "WORKSPACE_MUSIC_QUEUE_NAME", queue_name):
                await worker._workspace_music_persist_task_id(
                    job=job, task_id=task_id, backend="sunoapi"
                )
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(state.get("backend"), "sunoapi")
            self.assertEqual(job.get("resume_task_id"), task_id)
            self.assertEqual(job.get("resume_backend"), "sunoapi")
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)


if __name__ == "__main__":
    unittest.main()
