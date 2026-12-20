import ast
import os
import pathlib
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock, patch

os.environ.setdefault("REDIS_URL", os.environ.get("NABEX_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"))

from app.services import workspace_worker_jobs as jobs
import worker_workspace_media as worker
from queue_redis import delete_reliable_job_state, get_reliable_job_state
import wan3_billing
import seedance25_billing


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


class Kling3KieReliableWorkerTests(unittest.TestCase):
    def test_atomic_charge_passes_kling_ledger_reason_to_existing_rpc(self):
        class FakeResponse:
            data = {
                "ok": True,
                "charged": True,
                "already_charged": False,
                "ledger_id": "ledger-1",
                "balance_tokens": 60,
                "telegram_user_id": 2002,
            }

        class FakeSupabase:
            def __init__(self):
                self.calls = []

            def rpc(self, name, args):
                self.calls.append((name, args))
                return self

            def execute(self):
                return FakeResponse()

        fake = FakeSupabase()
        with patch.object(wan3_billing, "supabase", fake), \
             patch.object(wan3_billing, "resolve_billing_user_id", return_value=2002):
            result = wan3_billing.charge_wan3_once(
                2002,
                40,
                reason="kling3_kie_create",
                ref_id="12345678-1234-4234-8234-123456789abc",
                meta={"model": "Kling 3.0 - New"},
            )
        self.assertTrue(result["charged"])
        self.assertEqual(len(fake.calls), 1)
        rpc_name, args = fake.calls[0]
        self.assertEqual(rpc_name, "nabex_wan3_charge_once")
        self.assertEqual(args["p_reason"], "kling3_kie_create")
        self.assertEqual(args["p_amount"], 40)

    def test_atomic_refund_forwards_kling_reason_and_stable_reference(self):
        with patch.object(wan3_billing, "refund_seedance25_once", return_value=True) as refund, \
             patch.object(wan3_billing, "mark_wan3_refund_reconciled"):
            ok = wan3_billing.refund_wan3_once(
                2002,
                40,
                reason="kling3_kie_refund",
                ref_id="12345678-1234-4234-8234-123456789abc",
                meta={"origin": "telegram"},
            )
        self.assertTrue(ok)
        refund.assert_called_once_with(
            2002,
            40,
            reason="kling3_kie_refund",
            ref_id="12345678-1234-4234-8234-123456789abc",
            meta={"origin": "telegram"},
        )

    def test_kling_refund_validates_exact_charge_and_confirms_credit(self):
        class Response:
            def __init__(self, data):
                self.data = data

        class Query:
            def __init__(self):
                self.filters = {}

            def select(self, fields):
                return self

            def eq(self, key, value):
                self.filters[key] = value
                return self

            def limit(self, count):
                return self

            def execute(self):
                reason = self.filters.get("reason")
                if reason == "kling3_kie_create":
                    return Response([{"id":"c1","telegram_user_id":2002,"delta_tokens":-40,"reason":reason,"ref_id":"12345678-1234-4234-8234-123456789abc","meta":{"model":"Kling 3.0 - New"}}])
                if reason == "kling3_kie_refund":
                    return Response([{"id":"r1","telegram_user_id":2002,"delta_tokens":40,"reason":reason,"ref_id":"12345678-1234-4234-8234-123456789abc","meta":{"origin":"telegram"}}])
                return Response([])

        class FakeDB:
            def __init__(self):
                self.rpc_calls = []

            def table(self, name):
                return Query()

            def rpc(self, name, args):
                self.rpc_calls.append((name, args))
                return self

            def execute(self):
                return Response({"ok": True})

        fake = FakeDB()
        with patch.object(seedance25_billing, "supabase", fake), \
             patch.object(seedance25_billing, "resolve_billing_user_id", return_value=2002):
            ok = seedance25_billing.refund_seedance25_once(
                2002, 40, reason="kling3_kie_refund",
                ref_id="12345678-1234-4234-8234-123456789abc",
                meta={"origin":"telegram"},
            )
        self.assertTrue(ok)
        self.assertEqual(fake.rpc_calls[0][0], "nabex_seedance25_refund_once")
        self.assertEqual(fake.rpc_calls[0][1]["p_reason"], "kling3_kie_refund")

    def test_atomic_refund_rejects_unmapped_reason_before_credit(self):
        with patch.object(seedance25_billing, "supabase", object()), \
             patch.object(seedance25_billing, "resolve_billing_user_id", return_value=2002):
            with self.assertRaisesRegex(ValueError, "Unsupported atomic refund reason"):
                seedance25_billing.refund_seedance25_once(
                    2002, 40, reason="unknown_refund",
                    ref_id="12345678-1234-4234-8234-123456789abc",
                )

    def test_kling_refund_closes_matching_kling_source_charge(self):
        with patch.object(wan3_billing, "refund_seedance25_once", return_value=False) as refund, \
             patch.object(wan3_billing, "mark_wan3_refund_reconciled") as close:
            ok = wan3_billing.refund_wan3_once(
                2002, 40, reason="kling3_kie_refund",
                ref_id="12345678-1234-4234-8234-123456789abc",
                meta={"stage":"retry"},
            )
        self.assertFalse(ok)
        close.assert_called_once_with(
            "12345678-1234-4234-8234-123456789abc",
            stage="refund_rpc_confirmed",
            charge_reason="kling3_kie_create",
        )

    def test_kling_task_id_and_unknown_submission_are_persisted_to_billing_ledger(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        persist = source[source.index("async def _kling3_kie_persist_task_id"):source.index("async def _kling3_kie_lease_heartbeat")]
        self.assertIn("patch_wan3_charge_meta", persist)
        self.assertIn('"provider_task_id": task', persist)
        self.assertIn('charge_reason="kling3_kie_create"', persist)
        unknown = source[source.index("except Kling3KieSubmissionUnknownError"):source.index("except Exception as exc:", source.index("except Kling3KieSubmissionUnknownError"))]
        self.assertIn('"wan3_manual_review_required": True', unknown)
        self.assertIn('charge_reason="kling3_kie_create"', unknown)
        self.assertIn('meta.get("wan3_manual_review_required")', source)
        billing = (ROOT / "wan3_billing.py").read_text(encoding="utf-8")
        self.assertIn('"kling3_kie_create"', billing)
        self.assertIn('"kling3_turbo_create"', billing)
        self.assertIn('"workspace_topaz_photo"', billing)
        self.assertIn('.contains("meta", {"wan3_recovery_open": True})', billing)

    def test_existing_media_worker_starts_dedicated_kling_consumer(self):
        tree = _tree("worker_workspace_media.py")
        main = _function(tree, "main")
        self.assertIn("_kling3_kie_worker_slot", {
            item.id for item in ast.walk(main) if isinstance(item, ast.Name)
        })
        slot = _function(tree, "_kling3_kie_worker_slot")
        calls = _calls(slot)
        for required in ("dequeue_reliable_job", "ack_reliable_job",
                         "set_reliable_job_state", "process_tg_kling3_kie_video_job"):
            self.assertIn(required, calls)
        self.assertIn("review_required", ast.get_source_segment(
            (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8"), slot
        ))

    def test_task_id_is_persisted_to_billing_ledger_before_redis_and_verified(self):
        tree = _tree("worker_workspace_media.py")
        persist = _function(tree, "_kling3_kie_persist_task_id")
        calls = _calls(persist)
        self.assertIn("set_reliable_job_state", calls)
        self.assertIn("get_reliable_job_state", calls)
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        persist_source = source[source.index("async def _kling3_kie_persist_task_id"):source.index("async def _kling3_kie_lease_heartbeat")]
        self.assertIn("patch_wan3_charge_meta", persist_source)
        self.assertLess(persist_source.index("patch_wan3_charge_meta"), persist_source.index("set_reliable_job_state"))
        self.assertIn("touch_reliable_job", _calls(_function(tree, "_kling3_kie_lease_heartbeat")))

    def test_telegram_handler_uses_reliable_queue_and_uuid_charge_reference(self):
        source = (ROOT / "kling3_kie_telegram_handler.py").read_text(encoding="utf-8")
        self.assertIn("enqueue_reliable_job(job, queue_name=queue_name)", source)
        self.assertIn("ref_id = str(uuid4())", source)
        self.assertIn("charge_wan3_once(", source)
        self.assertIn('reason="kling3_kie_create"', source)
        self.assertNotIn("add_tokens(", source)
        self.assertNotIn("enqueue_job(job, queue_name=queue_name)", source)

    def test_charge_metadata_matches_kling_sql_candidate_contract(self):
        handler = (ROOT / "kling3_kie_telegram_handler.py").read_text(encoding="utf-8")
        billing = (ROOT / "wan3_billing.py").read_text(encoding="utf-8")
        candidate = (ROOT / "docs" / "NANO_BANANA_3_CHARGE_CANDIDATE.sql").read_text(encoding="utf-8")
        for field in (
            "provider", "model", "origin", "mode", "kie_mode", "duration",
            "wan3_job_id", "wan3_queue_name", "wan3_refund_reason", "wan3_refund_tokens",
        ):
            self.assertIn(f'"{field}"', handler)
            self.assertIn(f"p_meta->>'{field}'", candidate)
        self.assertIn('reason="kling3_kie_create"', handler)
        self.assertIn('"kling3_kie_create"', billing)
        self.assertIn("KLING3_KIE_QUEUE_NAME", handler)
        self.assertIn('os.getenv("KLING3_KIE_QUEUE_NAME", "kling3_kie")', handler)
        self.assertIn('os.getenv("KLING3_KIE_QUEUE_NAME", "kling3_kie")', (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8"))


class Kling3KieProcessorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = {
            "job_id": "kling-job-1",
            "chat_id": 1001,
            "user_id": 2002,
            "prompt": "Cinematic ocean",
            "duration": 5,
            "mode": "text_to_video",
            "kie_mode": "pro",
            "aspect_ratio": "16:9",
            "enable_audio": False,
            "charge_tokens": 40,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
            "refund_reason": "kling3_kie_refund",
        }
        self.send_video = patch.object(jobs, "_tg_send_video_url", new=AsyncMock()).start()
        self.send_message = patch.object(jobs, "_tg_send_message", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    async def test_redis_persists_kling_task_id_for_recovery(self):
        queue_name = f"kling3_kie_test_{uuid4().hex}"
        job_id = f"kling_job_{uuid4().hex}"
        task_id = f"kie_{uuid4().hex}"
        job = {
            "job_id": job_id,
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        try:
            with patch.object(worker, "KLING3_KIE_QUEUE_NAME", queue_name), \
                 patch.object(worker, "patch_wan3_charge_meta", return_value=True) as ledger_patch:
                await worker._kling3_kie_persist_task_id(job=job, task_id=task_id)
                state = await get_reliable_job_state(queue_name=queue_name, job_id=job_id)
                ledger_patch.assert_called_once()
                self.assertEqual(ledger_patch.call_args.kwargs["charge_reason"], "kling3_kie_create")
            self.assertEqual(state.get("task_id"), task_id)
            self.assertEqual(state.get("phase"), "provider_running")
            self.assertEqual(job.get("resume_task_id"), task_id)
            self.assertEqual(job.get("provider_task_id"), task_id)
        finally:
            await delete_reliable_job_state(queue_name=queue_name, job_id=job_id)

    async def test_missing_redis_task_state_recovers_from_billing_ledger(self):
        job = {
            "job_id": "kling-job-ledger-recovery",
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        with patch.object(worker, "get_wan3_charge_meta", return_value={"provider_task_id": "kie-task-durable"}) as read_ledger, \
             patch.object(worker, "set_reliable_job_state", new=AsyncMock()) as restore_state:
            task_id = await worker._kling3_kie_resolve_task_id(job=job, state={})
        self.assertEqual(task_id, "kie-task-durable")
        read_ledger.assert_called_once_with(
            job["charge_ref_id"], charge_reason="kling3_kie_create"
        )
        restore_state.assert_awaited_once()
        self.assertEqual(restore_state.await_args.kwargs["updates"]["task_id"], "kie-task-durable")
        self.assertEqual(restore_state.await_args.kwargs["updates"]["recovered_from"], "billing_ledger")

    async def test_ambiguous_provider_submission_marker_blocks_second_create(self):
        job = {
            "job_id": "kling-job-ambiguous",
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        with patch.object(worker, "get_wan3_charge_meta", return_value={
            "kling3_provider_submission_started": True,
        }):
            with self.assertRaises(worker.Kling3KieSubmissionUnknownError):
                await worker._kling3_kie_resolve_task_id(job=job, state={})

    async def test_manual_review_marker_blocks_second_create(self):
        job = {
            "job_id": "kling-job-review",
            "charge_ref_id": "12345678-1234-4234-8234-123456789abc",
        }
        with patch.object(worker, "get_wan3_charge_meta", return_value={
            "wan3_manual_review_required": True,
        }):
            with self.assertRaises(worker.Kling3KieSubmissionUnknownError):
                await worker._kling3_kie_resolve_task_id(job=job, state={})

    async def test_redis_task_state_takes_precedence_over_billing_lookup(self):
        with patch.object(worker, "get_wan3_charge_meta") as read_ledger:
            task_id = await worker._kling3_kie_resolve_task_id(
                job={"job_id": "kling-job-redis", "charge_ref_id": "12345678-1234-4234-8234-123456789abc"},
                state={"task_id": "kie-task-redis"},
            )
        self.assertEqual(task_id, "kie-task-redis")
        read_ledger.assert_not_called()

    async def test_recovery_uses_existing_task_without_create(self):
        normalized = {"status": "succeeded", "finished": True, "video_url": "https://cdn.example/video.mp4"}
        with patch.object(jobs, "create_kling3_kie_task", new=AsyncMock()) as create, \
             patch.object(jobs, "get_kling3_kie_task", new=AsyncMock(return_value={"state": "success"})), \
             patch.object(jobs, "normalize_kling3_kie_task", return_value=normalized):
            ok = await jobs.process_tg_kling3_kie_video_job(
                {**self.job, "resume_task_id": "kie-task-123"}
            )
        self.assertTrue(ok)
        create.assert_not_awaited()
        self.send_video.assert_awaited_once_with(
            1001, "https://cdn.example/video.mp4", caption="✅ Kling 3.0 - New готов"
        )

    async def test_pre_submit_marker_runs_before_provider_create(self):
        events = []
        async def mark_started():
            events.append("marker")
        async def create_task(**kwargs):
            events.append("provider_create")
            return {"data": {"taskId": "kie-task-order"}}
        async def poll_task(task_id):
            return {"state": "success"}
        with patch.object(jobs, "create_kling3_kie_task", new=AsyncMock(side_effect=create_task)), patch.object(jobs, "get_kling3_kie_task", new=AsyncMock(side_effect=poll_task)), patch.object(jobs, "normalize_kling3_kie_task", return_value={"status": "succeeded", "finished": True, "video_url": "https://cdn.example/video.mp4"}):
            ok = await jobs.process_tg_kling3_kie_video_job(
                self.job,
                on_provider_task_id=AsyncMock(),
                before_provider_submit=mark_started,
            )
        self.assertTrue(ok)
        self.assertEqual(events, ["marker", "provider_create"])

    async def test_explicit_terminal_failure_refunds_only_when_charge_exists(self):
        with patch.object(jobs, "create_kling3_kie_task", new=AsyncMock()) as create, \
             patch.object(jobs, "get_kling3_kie_task", new=AsyncMock(return_value={"state": "fail"})), \
             patch.object(jobs, "normalize_kling3_kie_task", return_value={
                 "status": "failed", "error_message": "provider failed"
             }), \
             patch.object(jobs, "ledger_ref_exists", return_value=True), \
             patch.object(jobs, "refund_wan3_once", return_value=True) as refund:
            create.return_value = {"data": {"taskId": "kie-task-fail"}}
            ok = await jobs.process_tg_kling3_kie_video_job(
                self.job, on_provider_task_id=AsyncMock(), before_provider_submit=AsyncMock()
            )
        self.assertFalse(ok)
        refund.assert_called_once()
        refund.assert_called_once_with(
            2002,
            40,
            reason="kling3_kie_refund",
            ref_id="12345678-1234-4234-8234-123456789abc",
            meta={
                "origin": "tg_kling3_kie",
                "stage": "provider_terminal_fail",
                "error": "provider failed",
            },
        )
        self.send_message.assert_awaited_once()

    async def test_unconfirmed_atomic_refund_keeps_job_retryable(self):
        with patch.object(jobs, "create_kling3_kie_task", new=AsyncMock(
            return_value={"data": {"taskId": "kie-task-refund-pending"}}
        )), patch.object(jobs, "get_kling3_kie_task", new=AsyncMock(
            return_value={"state": "fail"}
        )), patch.object(jobs, "normalize_kling3_kie_task", return_value={
            "status": "failed", "error_message": "provider failed"
        }), patch.object(jobs, "ledger_ref_exists", side_effect=[True, False]), \
             patch.object(jobs, "refund_wan3_once", return_value=False) as refund:
            with self.assertRaisesRegex(RuntimeError, "requires retry without refund"):
                await jobs.process_tg_kling3_kie_video_job(
                    self.job, on_provider_task_id=AsyncMock(), before_provider_submit=AsyncMock()
                )
        refund.assert_called_once()
        self.send_message.assert_not_awaited()

    async def test_unknown_create_outcome_is_not_refunded(self):
        with patch.object(
            jobs, "create_kling3_kie_task",
            new=AsyncMock(side_effect=jobs.Kling3KieSubmissionUnknownError("network timeout")),
        ), patch.object(jobs, "add_tokens") as refund:
            with self.assertRaises(jobs.Kling3KieSubmissionUnknownError):
                await jobs.process_tg_kling3_kie_video_job(
                    self.job, before_provider_submit=AsyncMock()
                )
        refund.assert_not_called()
        self.send_message.assert_awaited_once()


    async def test_video_delivery_failure_after_provider_success_never_refunds(self):
        self.send_video.side_effect = RuntimeError("Telegram delivery timeout")
        with patch.object(
            jobs, "create_kling3_kie_task",
            new=AsyncMock(return_value={"data": {"taskId": "kie-task-delivery"}}),
        ), patch.object(
            jobs, "get_kling3_kie_task", new=AsyncMock(return_value={"state": "success"})
        ), patch.object(
            jobs, "normalize_kling3_kie_task",
            return_value={"status": "succeeded", "finished": True, "video_url": "https://cdn.example/video.mp4"},
        ), patch.object(jobs, "refund_wan3_once") as refund:
            with self.assertRaisesRegex(RuntimeError, "requires retry without refund"):
                await jobs.process_tg_kling3_kie_video_job(
                    self.job,
                    on_provider_task_id=AsyncMock(),
                    before_provider_submit=AsyncMock(),
                )
        refund.assert_not_called()
        self.send_video.assert_awaited_once()



class Kling3KieReconcilerSafetyTests(unittest.TestCase):
    def test_pre_submit_marker_blocks_automatic_orphan_refund(self):
        source = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        start = source.index("async def _wan3_reconcile_refunds_once")
        end = source.index("async def _wan3_refund_reconciler_loop", start)
        reconciler = source[start:end]
        for marker in (
            'meta.get("wan3_manual_review_required")',
            'meta.get("kling3_provider_submission_started")',
            'meta.get("kling3_turbo_submission_started")',
            'meta.get("topaz_provider_submission_started")',
            'meta.get("topaz_manual_review_required")',
        ):
            self.assertIn(marker, reconciler)
        self.assertLess(reconciler.index("topaz_provider_submission_started"), reconciler.index("refund_wan3_once"))
        self.assertIn("provider acceptance is unknown", reconciler)


    def test_enqueue_timeout_requires_durable_proof_before_refund(self):
        source = (ROOT / "kling3_kie_telegram_handler.py").read_text(encoding="utf-8")
        proof = source.index("reliable_job_was_enqueued")
        refund = source.index("mark_wan3_refund_pending", proof)
        self.assertLess(proof, refund)
        self.assertIn('if enqueue_proof is None:', source)
        self.assertIn('"wan3_manual_review_required": True', source)
        self.assertIn('if enqueue_proof is False:', source)
        self.assertIn('enqueue confirmed after transient error', source)
        self.assertNotIn('if enqueue_proof:', source)


if __name__ == "__main__":
    unittest.main()
