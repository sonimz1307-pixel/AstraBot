import ast
import pathlib
import unittest
from unittest.mock import AsyncMock, patch

import wan3_kie as kie
from app.services import workspace_worker_jobs as jobs
import worker_workspace_media as worker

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
