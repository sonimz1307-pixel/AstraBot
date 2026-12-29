import ast
import os
import pathlib
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/15")

from app.services import workspace_worker_jobs as jobs
import worker_workspace_media as worker
import kling3_turbo_kie as turbo
from kling3_turbo_kie import (
    Kling3TurboSubmissionUnknownError,
    Kling3TurboTaskFailedError,
    Kling3TurboTaskPendingError,
)
from queue_redis import delete_reliable_job_state, get_reliable_job_state


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _calls(node):
    # Include callable references passed to asyncio.to_thread as positional
    # arguments, not only direct Call.func names.
    names = set()
    for call in (item for item in ast.walk(node) if isinstance(item, ast.Call)):
        if isinstance(call.func, ast.Name):
            names.add(call.func.id)
        names.update(
            item.id for arg in call.args for item in ast.walk(arg)
            if isinstance(item, ast.Name)
        )
    return names


class Kling3TurboReliableWorkerTests(unittest.TestCase):
    def test_telegram_handler_uses_atomic_charge_and_refund_not_add_tokens(self):
        source = (ROOT / "kling3_turbo_telegram_handler.py").read_text(encoding="utf-8")
        self.assertIn("charge_wan3_once(", source)
        self.assertIn("refund_wan3_once(", source)
        self.assertIn("mark_wan3_refund_pending(", source)
        self.assertIn('reason="kling3_turbo_create"', source)
        self.assertNotIn("add_tokens(", source)
        self.assertNotIn("add_tokens,", source)

    def test_worker_refund_uses_atomic_rpc_not_check_then_add(self):
        tree = _tree("app/services/workspace_worker_jobs.py")
        processor = _function(tree, "process_tg_kling3_turbo_video_job")
        refund = next(
            node for node in ast.walk(processor)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_refund_once"
        )
        calls = _calls(refund)
        self.assertIn("refund_wan3_once", calls)
        self.assertIn("mark_wan3_refund_reconciled", calls)
        self.assertNotIn("add_tokens", calls)

    def test_charge_and_refund_sql_candidates_allow_turbo_source_pair(self):
        charge = (ROOT / "docs" / "NANO_BANANA_3_CHARGE_CANDIDATE.sql").read_text(encoding="utf-8")
        refund = (ROOT / "docs" / "KLING3_ATOMIC_REFUND_CANDIDATE.sql").read_text(encoding="utf-8")
        billing = (ROOT / "seedance25_billing.py").read_text(encoding="utf-8")
        self.assertIn("'kling3_turbo_create'", charge)
        self.assertIn("KLING3_TURBO_INVALID_METADATA", charge)
        self.assertIn("'kling3_turbo_refund' THEN 'kling3_turbo_create'", refund)
        self.assertIn("'kling3_turbo_create'", refund)
        self.assertIn('"kling3_turbo_refund": "kling3_turbo_create"', billing)


    def test_existing_worker_starts_dedicated_turbo_consumer(self):
        tree = _tree("worker_workspace_media.py")
        main = _function(tree, "main")
        names = {item.id for item in ast.walk(main) if isinstance(item, ast.Name)}
        self.assertIn("_kling3_turbo_worker_slot", names)
        slot = _function(tree, "_kling3_turbo_worker_slot")
        calls = _calls(slot)
        for required in ("dequeue_reliable_job", "ack_reliable_job",
                         "set_reliable_job_state", "process_tg_kling3_turbo_video_job"):
            self.assertIn(required, calls)

    def test_task_id_is_verified_in_redis_and_lease_is_heartbeated(self):
        tree = _tree("worker_workspace_media.py")
        persist = _function(tree, "_kling3_turbo_persist_task_id")
        self.assertIn("set_reliable_job_state", _calls(persist))
        self.assertIn("get_reliable_job_state", _calls(persist))
        self.assertIn("touch_reliable_job", _calls(_function(tree, "_kling3_turbo_lease_heartbeat")))

    def test_turbo_ambiguous_submission_uses_turbo_queue_not_grok(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = source.index("async def _kling3_turbo_worker_slot")
        end = source.index("async def _grok_persist_task_id", start)
        slot = source[start:end]
        self.assertIn('queue_name=KLING3_TURBO_QUEUE_NAME, job_id=job_id', slot)
        self.assertIn('ack_reliable_job(queue_name=KLING3_TURBO_QUEUE_NAME, job=job)', slot)
        self.assertNotIn("queue_name=GROK_RELIABLE_QUEUE_NAME", slot)

    def test_turbo_task_id_is_written_to_billing_ledger_before_redis_ack(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = source.index("async def _kling3_turbo_persist_task_id")
        end = source.index("async def _kling3_turbo_resolve_task_id", start)
        persist = source[start:end]
        self.assertIn("patch_wan3_charge_meta", persist)
        self.assertIn('charge_reason="kling3_turbo_create"', persist)
        self.assertLess(persist.index("patch_wan3_charge_meta"), persist.index("set_reliable_job_state"))

    def test_reconciler_quarantines_ambiguous_turbo_submissions(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = source.index("async def _wan3_reconcile_refunds_once")
        end = source.index("\n\nasync def ", start + 10)
        scan = source[start:end]
        self.assertIn('meta.get("kling3_turbo_submission_started")', scan)
        self.assertIn('meta.get("kling3_turbo_manual_review_required")', scan)
        self.assertIn('meta.get("kling3_provider_submission_started")', scan)

    def test_turbo_source_debit_is_visible_to_recovery_scan(self):
        billing = (ROOT / "wan3_billing.py").read_text(encoding="utf-8")
        handler = (ROOT / "kling3_turbo_telegram_handler.py").read_text(encoding="utf-8")
        self.assertIn('"kling3_turbo_create"', billing)
        self.assertIn('.contains("meta", {"wan3_recovery_open": True})', billing)
        self.assertIn('"wan3_recovery_open": True', handler)

    def test_turbo_source_debit_contains_reconciler_required_metadata(self):
        source = (ROOT / "kling3_turbo_telegram_handler.py").read_text(encoding="utf-8")
        for field in ("wan3_job_id", "wan3_queue_name", "wan3_refund_reason", "wan3_refund_tokens"):
            self.assertIn(f'"{field}"', source)
        self.assertIn('ledger_ref_exists(reason="kling3_turbo_refund", ref_id=ref_id)', source)

    def test_turbo_refund_verifies_ledger_before_closing_recovery_row(self):
        tree = _tree("app/services/workspace_worker_jobs.py")
        processor = _function(tree, "process_tg_kling3_turbo_video_job")
        refund = _function(processor, "_refund_once")
        calls = _calls(refund)
        self.assertIn("refund_wan3_once", calls)
        self.assertIn("ledger_ref_exists", calls)
        self.assertIn("mark_wan3_refund_reconciled", calls)
        self.assertNotIn("add_tokens", calls)

    def test_legacy_dispatch_migrates_turbo_before_any_direct_processing(self):
        tree = _tree("worker_workspace_media.py")
        handler = _function(tree, "_handle")
        source = ast.get_source_segment(
            (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8"), handler
        )
        self.assertEqual(source.count('kind == "tg_kling3_turbo_video_run"'), 1)
        self.assertIn("enqueue_reliable_job(job, queue_name=KLING3_TURBO_QUEUE_NAME)", source)
        self.assertNotIn("process_tg_kling3_turbo_video_job(job)", source)

    def test_telegram_handler_uses_reliable_queue_and_uuid_charge_ref(self):
        source = (ROOT / "kling3_turbo_telegram_handler.py").read_text(encoding="utf-8")
        self.assertIn("enqueue_reliable_job(job, queue_name=queue_name)", source)
        self.assertIn("ref_id = str(uuid4())", source)
        self.assertNotIn("enqueue_job(job, queue_name=queue_name)", source)


class Kling3TurboProviderFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_wait_resumes_existing_task_without_create(self):
        with patch.object(turbo, "create_kling3_turbo_task", new=AsyncMock()) as create, \
             patch.object(turbo, "get_kling3_turbo_task", new=AsyncMock(return_value={
                 "data": {"state": "success", "resultJson": {"video_url": "https://cdn.example/resumed.mp4"}}
             })), patch.object(turbo, "asyncio_sleep", new=AsyncMock()):
            task_id, _raw, video_url = await turbo.run_kling3_turbo_task_and_wait(
                prompt="ignored after resume",
                resume_task_id="kie-task-existing",
            )
        self.assertEqual(task_id, "kie-task-existing")
        self.assertEqual(video_url, "https://cdn.example/resumed.mp4")
        create.assert_not_awaited()


class Kling3TurboProcessorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = {
            "job_id": "kling-turbo-job-1",
            "chat_id": 1001,
            "user_id": 2002,
            "mode": "text_to_video",
            "prompt": "Cinematic mountains",
            "duration": 5,
            "resolution": "720p",
            "aspect_ratio": "16:9",
            "charge_tokens": 6,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
            "refund_reason": "kling3_turbo_refund",
        }
        patch.object(jobs, "_tg_send_video_url", new=AsyncMock()).start()
        self.send_message = patch.object(jobs, "_tg_send_message", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    async def test_known_task_resumes_without_new_create(self):
        with patch.object(
            jobs, "run_kling3_turbo_task_and_wait",
            new=AsyncMock(return_value=("kie-task-existing", {}, "https://cdn.example/video.mp4")),
        ) as runner:
            ok = await jobs.process_tg_kling3_turbo_video_job(
                {**self.job, "resume_task_id": "kie-task-existing"},
                on_provider_task_id=AsyncMock(),
            )
        self.assertTrue(ok)
        self.assertEqual(runner.await_args.kwargs["resume_task_id"], "kie-task-existing")

    async def test_unknown_create_outcome_is_not_refunded(self):
        with patch.object(
            jobs, "run_kling3_turbo_task_and_wait",
            new=AsyncMock(side_effect=Kling3TurboSubmissionUnknownError("network timeout")),
        ), patch.object(jobs, "add_tokens") as refund:
            with self.assertRaises(Kling3TurboSubmissionUnknownError):
                await jobs.process_tg_kling3_turbo_video_job(self.job, before_provider_submit=AsyncMock())
        refund.assert_not_called()
        self.send_message.assert_awaited_once()

    async def test_pending_task_is_not_refunded(self):
        with patch.object(
            jobs, "run_kling3_turbo_task_and_wait",
            new=AsyncMock(side_effect=Kling3TurboTaskPendingError("poll timeout", task_id="kie-task-1")),
        ), patch.object(jobs, "add_tokens") as refund:
            with self.assertRaises(Kling3TurboTaskPendingError):
                await jobs.process_tg_kling3_turbo_video_job(
                    {**self.job, "resume_task_id": "kie-task-1"},
                    on_provider_task_id=AsyncMock(),
                )
        refund.assert_not_called()

    async def test_pre_submit_marker_runs_before_turbo_provider_create(self):
        events = []
        async def marker():
            events.append("marker")
        async def runner(**kwargs):
            events.append("provider_create")
            return ("kie-task-new", {}, "https://cdn.example/turbo.mp4")
        with patch.object(jobs, "run_kling3_turbo_task_and_wait", new=AsyncMock(side_effect=runner)):
            ok = await jobs.process_tg_kling3_turbo_video_job(
                self.job, on_provider_task_id=AsyncMock(), before_provider_submit=marker
            )
        self.assertTrue(ok)
        self.assertEqual(events, ["marker", "provider_create"])

    async def test_terminal_failure_refunds_only_after_original_charge_verification(self):
        with patch.object(
            jobs, "run_kling3_turbo_task_and_wait",
            new=AsyncMock(side_effect=Kling3TurboTaskFailedError("provider terminal fail")),
        ), patch.object(jobs, "ledger_ref_exists", side_effect=[True, True]), \
             patch.object(jobs, "refund_wan3_once", return_value=True) as refund, \
             patch.object(jobs, "mark_wan3_refund_reconciled", return_value=True) as reconciled:
            ok = await jobs.process_tg_kling3_turbo_video_job(self.job, before_provider_submit=AsyncMock())
        self.assertFalse(ok)
        refund.assert_called_once()
        reconciled.assert_called_once()
        self.send_message.assert_awaited_once()

    async def test_redis_loss_recovers_turbo_task_id_from_billing_ledger(self):
        job = {
            "job_id": "turbo-ledger-recovery",
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        with patch.object(worker, "get_wan3_charge_meta", return_value={"provider_task_id": "kie-task-durable"}) as read_ledger, \
             patch.object(worker, "set_reliable_job_state", new=AsyncMock()) as restore:
            task_id = await worker._kling3_turbo_resolve_task_id(job=job, state={})
        self.assertEqual(task_id, "kie-task-durable")
        read_ledger.assert_called_once_with(job["charge_ref_id"], charge_reason="kling3_turbo_create")
        restore.assert_awaited_once()

    async def test_ambiguous_turbo_submission_blocks_second_create(self):
        job = {
            "job_id": "turbo-ambiguous",
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        with patch.object(worker, "get_wan3_charge_meta", return_value={
            "kling3_turbo_submission_started": True,
        }):
            with self.assertRaises(Kling3TurboSubmissionUnknownError):
                await worker._kling3_turbo_resolve_task_id(job=job, state={})

    async def test_redis_persists_turbo_task_id(self):
        queue_name = f"kling3_turbo_test_{uuid4().hex}"
        job_id = f"job_{uuid4().hex}"
        task_id = f"kie_{uuid4().hex}"
        job = {"job_id": job_id, "charge_ref_id": "12345678-1234-4234-8234-123456789abc"}
        try:
            with patch.object(worker, "KLING3_TURBO_QUEUE_NAME", queue_name), \
                 patch.object(worker, "patch_wan3_charge_meta", return_value=True) as ledger_patch:
                await worker._kling3_turbo_persist_task_id(job=job, task_id=task_id)
                ledger_patch.assert_called_once()
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(job.get("resume_task_id"), task_id)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)


    def test_enqueue_timeout_requires_durable_proof_before_refund(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / "kling3_turbo_telegram_handler.py").read_text(encoding="utf-8")
        proof = source.index("reliable_job_was_enqueued")
        refund = source.index("mark_wan3_refund_pending", proof)
        self.assertLess(proof, refund)
        self.assertIn('if enqueue_proof is None:', source)
        self.assertIn('"kling3_turbo_manual_review_required": True', source)
        self.assertIn('if enqueue_proof is True:', source)


if __name__ == "__main__":
    unittest.main()
