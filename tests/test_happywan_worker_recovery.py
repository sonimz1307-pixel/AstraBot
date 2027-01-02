import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import happywan_worker
from happywan_worker import _happywan_reconcile_charge_row


def _row(now=None, *, age_seconds=3600, queue_name="happywan"):
    now = now or datetime.now(timezone.utc)
    created = now - timedelta(seconds=age_seconds)
    return {
        "telegram_user_id": 123,
        "delta_tokens": -40,
        "ref_id": "9c2a0000-0000-4000-8000-000000000001",
        "created_at": created.isoformat(),
        "meta": {
            "happywan_recovery_open": True,
            "happywan_job_id": "job-123",
            "happywan_queue_name": queue_name,
            "request_fingerprint": "a" * 64,
            "model": "happywan/video",
            "resolution": "720P",
            "origin": "telegram_video",
        },
    }


class HappyWanRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_retries_definitive_rejection_for_refund_without_new_submission(self):
        job = {"job_id": "job-rejected", "charge_ref_id": "charge-rejected", "kind": "tg_happywan_video_run"}
        handler = AsyncMock(return_value=False)
        acked = asyncio.Event()

        async def ack(**_):
            acked.set()
            return True

        async def dequeue(**_):
            if not acked.is_set():
                return job
            await asyncio.Event().wait()

        journal = SimpleNamespace(
            get_task_id=AsyncMock(return_value=""),
            get_rejection_code=AsyncMock(side_effect=[ConnectionError("temporary Redis error"), "401"]),
        )
        services = SimpleNamespace(process_tg_happywan_video_job=handler,
                                   process_workspace_video_job=AsyncMock())
        with (
            patch.dict(sys.modules, {"app.services.workspace_worker_jobs": services}),
            patch.object(happywan_worker, "dequeue_reliable_job", side_effect=dequeue),
            patch.object(happywan_worker, "get_reliable_job_state",
                         new=AsyncMock(return_value={"phase": "provider_submission_started"})),
            patch.object(happywan_worker, "load_happywan_task_id", return_value=""),
            patch.object(happywan_worker, "get_redis", new=AsyncMock()),
            patch.object(happywan_worker, "RedisHappyWanJournal", return_value=journal),
            patch.object(happywan_worker, "is_happywan_provider_submission_started", return_value=True),
            patch.object(happywan_worker, "_happywan_quarantine_unknown_submission", new=AsyncMock()) as quarantine,
            patch.object(happywan_worker, "set_reliable_job_state", new=AsyncMock()) as set_state,
            patch.object(happywan_worker, "wan3_release_enqueue_marker", new=AsyncMock()),
            patch.object(happywan_worker, "ack_reliable_job", side_effect=ack),
        ):
            worker = asyncio.create_task(happywan_worker._happywan_worker_slot(1))
            try:
                await asyncio.wait_for(acked.wait(), timeout=4)
                handler.assert_awaited_once()
                self.assertEqual(journal.get_rejection_code.await_count, 2)
                self.assertFalse(handler.await_args.args[0]["initial_submission"])
                self.assertEqual(set_state.await_args.kwargs["updates"]["terminal"], "failed")
                quarantine.assert_not_awaited()
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_supervisor_validates_queue_and_starts_slots_and_recovery(self):
        slot_started = asyncio.Event()
        recovery_started = asyncio.Event()
        started_slots = []
        child_tasks = []
        real_create_task = asyncio.create_task

        async def fake_slot(slot, intake):
            started_slots.append((slot, intake))
            slot_started.set()
            await asyncio.Event().wait()

        async def fake_recovery_loop():
            recovery_started.set()
            await asyncio.Event().wait()

        def capture_child_task(coro):
            task = real_create_task(coro)
            child_tasks.append(task)
            return task

        supervisor = None
        with patch.object(happywan_worker, "HAPPYWAN_CONCURRENCY", 2), \
             patch.object(happywan_worker, "assert_happywan_queue_isolated") as queue_guard, \
             patch.object(happywan_worker, "_happywan_worker_slot", side_effect=fake_slot), \
             patch.object(happywan_worker, "_happywan_recovery_loop", side_effect=fake_recovery_loop), \
             patch.object(asyncio, "create_task", side_effect=capture_child_task):
            try:
                supervisor = real_create_task(happywan_worker.run_happywan_worker())
                await asyncio.wait_for(
                    asyncio.gather(slot_started.wait(), recovery_started.wait()),
                    timeout=2,
                )
                self.assertEqual(set(started_slots), {(1, None), (2, None)})
                queue_guard.assert_called_once_with(happywan_worker.HAPPYWAN_QUEUE_NAME)
                self.assertEqual(len(child_tasks), 3)
            finally:
                if supervisor is not None:
                    supervisor.cancel()
                    await asyncio.gather(supervisor, return_exceptions=True)
                for task in child_tasks:
                    task.cancel()
                if child_tasks:
                    await asyncio.gather(*child_tasks, return_exceptions=True)

    async def test_supervisor_can_disable_recovery_for_staging_smoke_test(self):
        slot_started = asyncio.Event()
        child_tasks = []
        real_create_task = asyncio.create_task

        async def fake_slot(slot, intake):
            self.assertIsNone(intake)
            slot_started.set()
            await asyncio.Event().wait()

        def capture_child_task(coro):
            task = real_create_task(coro)
            child_tasks.append(task)
            return task

        supervisor = None
        with patch.object(happywan_worker, "HAPPYWAN_CONCURRENCY", 1), \
             patch.object(happywan_worker, "assert_happywan_queue_isolated") as queue_guard, \
             patch.object(happywan_worker, "_happywan_worker_slot", side_effect=fake_slot), \
             patch.object(
                 happywan_worker,
                 "_happywan_recovery_loop",
                 side_effect=AssertionError("staging smoke test must not start recovery"),
             ), \
             patch.object(asyncio, "create_task", side_effect=capture_child_task):
            try:
                supervisor = real_create_task(
                    happywan_worker.run_happywan_worker(enable_recovery=False)
                )
                await asyncio.wait_for(slot_started.wait(), timeout=2)
                queue_guard.assert_called_once_with(happywan_worker.HAPPYWAN_QUEUE_NAME)
                self.assertEqual(len(child_tasks), 1)
            finally:
                if supervisor is not None:
                    supervisor.cancel()
                    await asyncio.gather(supervisor, return_exceptions=True)
                for task in child_tasks:
                    task.cancel()
                if child_tasks:
                    await asyncio.gather(*child_tasks, return_exceptions=True)

    async def test_old_proven_orphan_is_refunded_and_closed(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", side_effect=[False, True]), \
             patch("happywan_worker.load_happywan_task_id", return_value=""), \
             patch("happywan_worker.get_reliable_job_state", new=AsyncMock(return_value={})), \
             patch("happywan_worker.reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch("happywan_worker.is_happywan_provider_submission_started", return_value=False), \
             patch("happywan_worker.refund_happywan_once", return_value=True) as refund, \
             patch("happywan_worker.mark_happywan_refund_reconciled", return_value=True) as closed:
            status = await _happywan_reconcile_charge_row(_row(now), now=now, grace_sec=900)
        self.assertEqual(status, "refunded")
        self.assertEqual(refund.call_count, 1)
        self.assertEqual(refund.call_args.args[0]["amount"], 40)
        closed.assert_called_once()

    async def test_existing_refund_is_only_marked_closed(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", return_value=True), \
             patch("happywan_worker.mark_happywan_refund_reconciled", return_value=True) as closed, \
             patch("happywan_worker.refund_happywan_once") as refund:
            status = await _happywan_reconcile_charge_row(_row(now), now=now)
        self.assertEqual(status, "already_refunded")
        refund.assert_not_called()
        closed.assert_called_once()

    async def test_persisted_task_id_prevents_refund(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", return_value=False), \
             patch("happywan_worker.load_happywan_task_id", return_value="kie-task-1"), \
             patch("happywan_worker.persist_happywan_task_id", return_value=True) as persist, \
             patch("happywan_worker.refund_happywan_once") as refund:
            status = await _happywan_reconcile_charge_row(_row(now), now=now)
        self.assertEqual(status, "task_id_found")
        persist.assert_called_once()
        refund.assert_not_called()

    async def test_redis_task_id_is_restored_to_billing_record(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", return_value=False), \
             patch("happywan_worker.load_happywan_task_id", return_value=""), \
             patch("happywan_worker.get_reliable_job_state", new=AsyncMock(return_value={"task_id": "kie-task-2"})), \
             patch("happywan_worker.persist_happywan_task_id", return_value=True) as persist, \
             patch("happywan_worker.refund_happywan_once") as refund:
            status = await _happywan_reconcile_charge_row(_row(now), now=now)
        self.assertEqual(status, "task_id_restored")
        persist.assert_called_once()
        refund.assert_not_called()

    async def test_queued_or_unknown_jobs_are_never_refunded(self):
        now = datetime.now(timezone.utc)
        for proof in (True, None):
            with self.subTest(proof=proof), \
                 patch("happywan_worker.happywan_refund_exists", return_value=False), \
                 patch("happywan_worker.load_happywan_task_id", return_value=""), \
                 patch("happywan_worker.get_reliable_job_state", new=AsyncMock(return_value={})), \
                 patch("happywan_worker.reliable_job_was_enqueued", new=AsyncMock(return_value=proof)), \
                 patch("happywan_worker.refund_happywan_once") as refund:
                status = await _happywan_reconcile_charge_row(_row(now), now=now)
            self.assertEqual(status, "queued_or_unknown")
            refund.assert_not_called()

    async def test_unknown_provider_submission_is_never_refunded(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", return_value=False), \
             patch("happywan_worker.load_happywan_task_id", return_value=""), \
             patch("happywan_worker.get_reliable_job_state", new=AsyncMock(return_value={})), \
             patch("happywan_worker.reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch("happywan_worker.is_happywan_provider_submission_started", return_value=True), \
             patch("happywan_worker.refund_happywan_once") as refund:
            status = await _happywan_reconcile_charge_row(_row(now), now=now)
        self.assertEqual(status, "provider_submission_unknown")
        refund.assert_not_called()

    async def test_grace_period_prevents_early_refund(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists", return_value=False), \
             patch("happywan_worker.load_happywan_task_id", return_value=""), \
             patch("happywan_worker.get_reliable_job_state", new=AsyncMock(return_value={})), \
             patch("happywan_worker.reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch("happywan_worker.is_happywan_provider_submission_started", return_value=False), \
             patch("happywan_worker.refund_happywan_once") as refund:
            status = await _happywan_reconcile_charge_row(_row(now, age_seconds=60), now=now, grace_sec=900)
        self.assertEqual(status, "grace_period")
        refund.assert_not_called()

    async def test_invalid_or_different_queue_is_not_refunded(self):
        now = datetime.now(timezone.utc)
        with patch("happywan_worker.happywan_refund_exists") as refund:
            status = await _happywan_reconcile_charge_row(_row(now, queue_name="other-queue"), now=now)
        self.assertEqual(status, "missing_identity")
        refund.assert_not_called()


if __name__ == "__main__":
    unittest.main()
