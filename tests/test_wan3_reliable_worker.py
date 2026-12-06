import ast
import os
import pathlib
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock, patch

os.environ.setdefault("REDIS_URL", os.environ.get("NABEX_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"))

import wan3_kie as kie
from app.services import workspace_worker_jobs as jobs
import worker_workspace_media as worker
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


class _FakeClient:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class Wan3ReliableWorkerStructureTests(unittest.TestCase):
    def test_worker_persists_submission_boundary_before_provider_call(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertIn('"phase": "provider_submission_started"', source)
        self.assertIn('phase == "provider_submission_started"', source)
        self.assertIn('"terminal": "manual_review"', source)
        self.assertIn('terminal == "manual_review"', source)

    def test_unknown_submission_quarantine_acks_but_preserves_state_and_marker(self):
        job = {"job_id": "wan3-unknown-job"}
        with (
            patch.object(worker, "set_reliable_job_state", new=AsyncMock()) as save_state,
            patch.object(worker, "ack_reliable_job", new=AsyncMock(return_value=True)) as ack,
            patch.object(worker, "delete_reliable_job_state", new=AsyncMock()) as delete_state,
            patch.object(worker, "wan3_release_enqueue_marker", new=AsyncMock()) as release_marker,
        ):
            import asyncio
            asyncio.run(worker._wan3_quarantine_unknown_submission(job))
        save_state.assert_awaited_once()
        saved = save_state.await_args.kwargs
        self.assertEqual(saved["updates"]["terminal"], "manual_review")
        self.assertEqual(saved["updates"]["phase"], "manual_review")
        ack.assert_awaited_once()
        delete_state.assert_not_awaited()
        release_marker.assert_not_awaited()


    def test_worker_starts_dedicated_consumer_and_uses_lease_ack_requeue(self):
        tree = _tree("worker_workspace_media.py")
        main = _function(tree, "main")
        self.assertIn("_wan3_worker_slot", {x.id for x in ast.walk(main) if isinstance(x, ast.Name)})
        slot = _function(tree, "_wan3_worker_slot")
        calls = _calls(slot)
        for required in ("dequeue_reliable_job", "ack_reliable_job",
                        "requeue_reliable_job", "set_reliable_job_state",
                        "process_tg_wan3_video_job"):
            self.assertIn(required, calls)
        self.assertIn("touch_reliable_job", _calls(_function(tree, "_wan3_lease_heartbeat")))

    def test_task_id_is_written_to_both_redis_and_financial_ledger_before_polling(self):
        tree = _tree("worker_workspace_media.py")
        persist = _function(tree, "_wan3_persist_task_id_reliably")
        calls = _calls(persist)
        referenced_names = {item.id for item in ast.walk(persist) if isinstance(item, ast.Name)}
        self.assertIn("_wan3_persist_task_id_to_ledger", referenced_names)
        self.assertIn("set_reliable_job_state", calls)
        self.assertIn("wan3_release_enqueue_marker", calls)

    def test_queue_guard_reserves_wan_queue_from_provider_collisions(self):
        source = (ROOT / "wan3_queue_guard.py").read_text(encoding="utf-8")
        self.assertIn("def assert_wan3_queue_isolated", source)
        worker_source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertIn('WAN3_QUEUE_NAME = (os.getenv("WAN3_QUEUE_NAME", "wan3")', worker_source)
        self.assertIn("assert_wan3_queue_isolated(WAN3_QUEUE_NAME)", worker_source)


class Wan3RedisPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_id_is_read_back_from_redis_before_provider_polling(self):
        queue_name = f"wan3_test_{uuid4().hex}"
        job_id = f"wan3_job_{uuid4().hex}"
        task_id = f"wan3_task_{uuid4().hex}"
        job = {
            "job_id": job_id,
            "charge_ref_id": f"charge_{uuid4().hex}",
        }
        try:
            with (
                patch.object(worker, "WAN3_QUEUE_NAME", queue_name),
                patch.object(worker, "_wan3_persist_task_id_to_ledger", return_value=True),
                patch.object(worker, "wan3_release_enqueue_marker", new=AsyncMock()) as release_marker,
            ):
                await worker._wan3_persist_task_id_reliably(job=job, task_id=task_id)
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(state.get("phase"), "provider_running")
            self.assertEqual(job.get("resume_task_id"), task_id)
            self.assertEqual(job.get("provider_task_id"), task_id)
            release_marker.assert_awaited_once_with(queue_name=queue_name, job_id=job_id)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)


class Wan3CreateTaskSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_lost_create_task_response_is_pending_not_refundable(self):
        with (
            patch.object(kie.httpx, "AsyncClient", return_value=_FakeClient()),
            patch.object(kie, "_request_json", new=AsyncMock(side_effect=TimeoutError("response lost"))),
        ):
            with self.assertRaises(kie.Wan3TaskPendingError):
                await kie._run_task(input_payload={"prompt": "test"})
        # The pending classification is consumed by the Telegram processor,
        # which must not refund or submit another createTask request.

    async def test_create_task_without_task_id_is_ambiguous(self):
        with (
            patch.object(kie.httpx, "AsyncClient", return_value=_FakeClient()),
            patch.object(kie, "_request_json", new=AsyncMock(return_value={"data": {}})),
        ):
            with self.assertRaises(kie.Wan3TaskPendingError):
                await kie._run_task(input_payload={"prompt": "test"})

    async def test_processor_does_not_refund_uncertain_create_task(self):
        job = {
            "job_id": "wan3-test-job",
            "chat_id": 1001,
            "user_id": 2002,
            "mode": "text_to_video",
            "prompt": "A cinematic landscape",
            "resolution": "720p",
            "duration": 5,
            "aspect_ratio": "16:9",
            "enable_audio": True,
            "charge_tokens": 25,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
            "refund_reason": "wan3_video_refund",
        }
        with (
            patch.object(jobs, "run_wan3_video", new=AsyncMock(
                side_effect=jobs.Wan3TaskPendingError("createTask response lost")
            )),
            patch.object(jobs, "refund_wan3_once") as refund,
        ):
            with self.assertRaises(jobs.Wan3TaskPendingError):
                await jobs.process_tg_wan3_video_job(job)
        refund.assert_not_called()

    async def test_existing_task_resumes_without_new_provider_submission(self):
        job = {
            "job_id": "wan3-resume-job",
            "chat_id": 1001,
            "user_id": 2002,
            "mode": "text_to_video",
            "prompt": "Resume",
            "resolution": "720p",
            "duration": 5,
            "aspect_ratio": "16:9",
            "enable_audio": True,
            "charge_tokens": 25,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
            "refund_reason": "wan3_video_refund",
            "resume_task_id": "existing-wan-task",
        }
        with (
            patch.object(jobs, "run_wan3_video", new=AsyncMock(
                return_value="https://cdn.example/video.mp4"
            )) as runner,
            patch.object(jobs, "_tg_send_video_url", new=AsyncMock()),
            patch.object(jobs, "refund_wan3_once") as refund,
        ):
            ok = await jobs.process_tg_wan3_video_job(job)
        self.assertTrue(ok)
        self.assertEqual(runner.await_args.kwargs["resume_task_id"], "existing-wan-task")
        refund.assert_not_called()


if __name__ == "__main__":
    unittest.main()
