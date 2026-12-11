import ast
import os
import pathlib
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/15")

from app.services import workspace_worker_jobs as jobs
import worker_workspace_media as worker
from veo31_fast_relax_kie import Veo31FastRelaxTaskFailedError, Veo31FastRelaxPendingError
from queue_redis import delete_reliable_job_state, get_reliable_job_state

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def _function(tree, name):
    return next(node for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def _calls(node):
    return {item.func.id for item in ast.walk(node)
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)}


class Veo31FastRelaxReliableWorkerTests(unittest.TestCase):
    def test_existing_worker_starts_dedicated_veo31_fast_relax_consumer(self):
        tree = _tree("worker_workspace_media.py")
        main = _function(tree, "main")
        names = {item.id for item in ast.walk(main) if isinstance(item, ast.Name)}
        self.assertIn("_veo31_fast_relax_worker_slot", names)
        slot = _function(tree, "_veo31_fast_relax_worker_slot")
        calls = _calls(slot)
        for required in ("dequeue_reliable_job", "ack_reliable_job",
                         "set_reliable_job_state", "process_tg_veo_relax_video_job"):
            self.assertIn(required, calls)

    def test_ambiguous_submission_is_quarantined_before_retry(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertIn('"phase": "provider_submission_started"', source)
        self.assertIn('phase == "provider_submission_started"', source)
        self.assertIn('"terminal": "review_required"', source)
        self.assertIn('"error_code": "provider_submission_unknown"', source)

    def test_task_id_is_verified_and_lease_is_heartbeated(self):
        tree = _tree("worker_workspace_media.py")
        persist = _function(tree, "_veo31_fast_relax_persist_task_id")
        self.assertIn("set_reliable_job_state", _calls(persist))
        self.assertIn("get_reliable_job_state", _calls(persist))
        self.assertIn("touch_reliable_job", _calls(_function(tree, "_veo31_fast_relax_lease_heartbeat")))
        self.assertIn("_veo31_fast_relax_persist_usage", _calls(_function(tree, "_veo31_fast_relax_worker_slot")))

    def test_legacy_dispatch_migrates_veo31_fast_relax_to_reliable_queue(self):
        tree = _tree("worker_workspace_media.py")
        handler = _function(tree, "_handle")
        source = ast.get_source_segment((ROOT / "worker_workspace_media.py").read_text(encoding="utf-8"), handler)
        self.assertIn('kind == "tg_veo_relax_video_run"', source)
        self.assertIn("enqueue_reliable_job(job, queue_name=VEO31_FAST_RELAX_QUEUE_NAME)", source)
        self.assertNotIn("process_tg_veo_relax_video_job(job)", source)

    def test_veo31_fast_relax_queue_is_reserved_against_collisions(self):
        source = (ROOT / "wan3_queue_guard.py").read_text(encoding="utf-8")
        self.assertIn('(\"VEO31_FAST_RELAX_QUEUE_NAME\", \"veo31_fast_relax\")', source)


class Veo31FastRelaxProcessorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = {
            "job_id": "veo31_fast_relax-job-1", "chat_id": 1001, "user_id": 2002,
            "mode": "text_to_video", "prompt": "A slow cinematic pan",
            "duration": 8, "resolution": "1080p", "aspect_ratio": "16:9",
            "charge_tokens": 4, "charge_ref_id": str(uuid4()),
            "refund_reason": "veo31_fast_relax_video_refund",
        }
        self.video = patch.object(jobs, "_tg_send_video_url", new=AsyncMock()).start()
        self.message = patch.object(jobs, "_tg_send_message", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    async def test_known_task_resumes_without_new_submission(self):
        usage_callback = AsyncMock()
        with patch.object(jobs, "run_veo31_fast_relax", new=AsyncMock(return_value="https://cdn.example/video.mp4")) as runner:
            ok = await jobs.process_tg_veo_relax_video_job(
                {**self.job, "resume_task_id": "veo-task-existing"},
                on_provider_task_id=AsyncMock(),
                on_provider_usage=usage_callback,
            )
        self.assertTrue(ok)
        self.assertEqual(runner.await_args.kwargs["resume_task_id"], "veo-task-existing")
        self.assertIs(runner.await_args.kwargs["on_provider_usage"], usage_callback)

    async def test_pending_known_task_is_not_refunded(self):
        with patch.object(jobs, "run_veo31_fast_relax", new=AsyncMock(
            side_effect=Veo31FastRelaxPendingError("poll timeout"))), patch.object(jobs, "add_tokens") as refund:
            with self.assertRaises(Veo31FastRelaxPendingError):
                await jobs.process_tg_veo_relax_video_job(
                    {**self.job, "resume_task_id": "veo-task-pending"},
                    on_provider_task_id=AsyncMock(),
                )
        refund.assert_not_called()

    async def test_terminal_failure_refunds_only_after_charge_verification(self):
        with (
            patch.object(jobs, "run_veo31_fast_relax", new=AsyncMock(
                side_effect=Veo31FastRelaxTaskFailedError("provider terminal failure"))),
            patch.object(jobs, "ledger_ref_exists", side_effect=[True, False]),
            patch.object(jobs, "add_tokens") as refund,
        ):
            ok = await jobs.process_tg_veo_relax_video_job(self.job)
        self.assertFalse(ok)
        refund.assert_called_once()

    async def test_redis_persists_veo31_fast_relax_provider_usage(self):
        queue_name = "veo31_fast_relax_usage_test_" + uuid4().hex
        job_id = "job_" + uuid4().hex
        task_id = "kie_" + uuid4().hex
        job = {"job_id": job_id, "provider_task_id": task_id}
        usage = {
            "provider": "kie",
            "provider_task_id": task_id,
            "model": "veo3_lite",
            "resolution": "1080p",
            "credits_consumed": 35,
            "unit": "kie_credit",
            "source": "kie_jobs_recordInfo",
            "observed_at": "2026-12-09T08:05:00+00:00",
        }
        try:
            with patch.object(worker, "VEO31_FAST_RELAX_QUEUE_NAME", queue_name):
                await worker._veo31_fast_relax_persist_usage(job=job, usage=usage)
                replay = {**usage, "observed_at": "2026-12-09T08:20:00+00:00"}
                await worker._veo31_fast_relax_persist_usage(job=job, usage=replay)
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("provider_usage"), usage)
            self.assertEqual(job.get("provider_usage"), usage)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)

    async def test_redis_persists_veo31_fast_relax_task_id(self):
        queue_name = "veo31_fast_relax_test_" + uuid4().hex
        job_id = "job_" + uuid4().hex
        task_id = "kie_" + uuid4().hex
        job = {"job_id": job_id}
        try:
            with patch.object(worker, "VEO31_FAST_RELAX_QUEUE_NAME", queue_name):
                await worker._veo31_fast_relax_persist_task_id(job=job, task_id=task_id)
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(job.get("resume_task_id"), task_id)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)


if __name__ == "__main__":
    unittest.main()
