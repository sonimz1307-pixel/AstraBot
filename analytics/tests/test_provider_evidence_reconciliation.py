import json
import unittest
from unittest.mock import AsyncMock, patch

from analytics.provider_evidence_reconciliation import (
    ingest_provider_snapshot,
    ingest_provider_snapshot_from_redis,
    ingest_provider_snapshots_batch_from_redis,
)


class ProviderEvidenceReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.analytics = object()
        self.ledger = object()
        self.job = {
            "job_id": "job-123",
            "generation_id": "generation-123",
            "charge_ref_id": "charge-456",
            "payload": {"ai": "suno"},
        }
        self.state = {
            "task_id": "task-789",
            "phase": "provider_running",
            "backend": "sunoapi",
            "model": "suno-v5",
        }

    def call_route(self, route, **kwargs):
        return ingest_provider_snapshot(
            self.analytics,
            self.ledger,
            route=route,
            job=kwargs.pop("job", self.job),
            redis_state=kwargs.pop("redis_state", self.state),
            model=kwargs.pop("model", "model-x"),
            observed_at="2026-12-06T12:00:00Z",
            **kwargs,
        )

    @patch("analytics.provider_evidence_reconciliation.ingest_seedance25_provider_generation_evidence")
    def test_seedance_dispatches_only_explicit_durable_identifiers(self, adapter):
        adapter.return_value = {"inserted": True}
        result = self.call_route("seedance25")
        self.assertTrue(result["inserted"])
        adapter.assert_called_once_with(
            self.analytics, self.ledger,
            charge_ref_id="charge-456",
            internal_job_id="job-123",
            provider_task_id="task-789",
            model="model-x",
            observed_at="2026-12-06T12:00:00Z",
        )

    @patch("analytics.provider_evidence_reconciliation.ingest_kling3_kie_provider_generation_evidence")
    def test_kling_kie_route_is_allowlisted(self, adapter):
        self.call_route("kling3_kie")
        adapter.assert_called_once()

    @patch("analytics.provider_evidence_reconciliation.ingest_kling3_turbo_provider_generation_evidence")
    def test_kling_turbo_route_is_allowlisted(self, adapter):
        self.call_route("kling3_turbo")
        adapter.assert_called_once()

    @patch("analytics.provider_evidence_reconciliation.ingest_workspace_music_redis_state")
    def test_music_dispatch_preserves_backend_from_redis_snapshot(self, adapter):
        self.call_route("workspace_music")
        adapter.assert_called_once_with(
            self.analytics, self.ledger,
            job=self.job,
            redis_state=self.state,
            model="model-x",
            observed_at="2026-12-06T12:00:00Z",
        )

    @patch("analytics.provider_evidence_reconciliation.ingest_workspace_music_redis_state")
    def test_music_rejects_missing_generation_identity_before_adapter(self, adapter):
        incomplete = {**self.job}
        incomplete.pop("generation_id")
        with self.assertRaisesRegex(ValueError, "generation_id"):
            self.call_route("workspace_music", job=incomplete)
        adapter.assert_not_called()

    @patch("analytics.provider_evidence_reconciliation.ingest_nano_banana_3_provider_usage_from_redis_state")
    def test_nano_banana_3_route_dispatches_only_explicit_usage_snapshot(self, adapter):
        adapter.return_value = {"inserted": True, "usage_inserted": True}
        job = {
            "job_id": "generation-123",
            "generation_id": "generation-123",
            "provider": "nano_banana_3",
            "model": "nano-banana-3",
            "kind": "workspace_image_run",
            "charge_ref_id": "charge-456",
            "charge_reason": "nano_banana_3",
            "charge_tokens": 6,
            "charge_fingerprint": "fingerprint",
            "resolution": "2K",
        }
        state = {
            "submission_state": "terminal",
            "provider_usage": {
                "provider": "kie", "model": "nano-banana-3",
                "provider_task_id": "kie-task-789", "status": "success",
                "credits_consumed": "6", "usage_unit": "kie_credit",
                "resolution": "2K", "source": "kie_jobs_recordInfo",
                "observed_at": "2026-12-12T10:00:00+00:00",
            },
        }
        result = self.call_route("nano_banana_3", job=job, redis_state=state)
        self.assertTrue(result["usage_inserted"])
        adapter.assert_called_once_with(
            self.analytics, self.ledger, job=job, redis_state=state,
            observed_at="2026-12-06T12:00:00Z",
        )

    @patch("analytics.provider_evidence_reconciliation.ingest_veo31_fast_relax_provider_usage_from_redis_state")
    def test_veo31_fast_relax_dispatches_completed_usage_snapshot(self, adapter):
        adapter.return_value = {"inserted": True, "usage_inserted": True}
        state = {
            "task_id": "kie-veo-task-1",
            "phase": "completed",
            "terminal": "completed",
            "charge_ref_id": "charge-456",
            "provider_usage": {
                "provider": "kie",
                "provider_task_id": "kie-veo-task-1",
                "model": "veo3_lite",
                "resolution": "1080p",
                "credits_consumed": 35,
                "unit": "kie_credit",
                "source": "kie_jobs_recordInfo",
            },
        }
        result = self.call_route("veo31_fast_relax", redis_state=state)
        self.assertTrue(result["usage_inserted"])
        adapter.assert_called_once_with(
            self.analytics, self.ledger,
            job=self.job,
            redis_state=state,
            observed_at="2026-12-06T12:00:00Z",
        )

    def test_veo31_fast_relax_is_allowlisted_but_missing_usage_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "provider usage"):
            self.call_route("veo31_fast_relax", redis_state={
                "task_id": "kie-veo-task-1",
                "phase": "completed",
                "terminal": "completed",
                "charge_ref_id": "charge-456",
            })

    @patch("analytics.provider_evidence_reconciliation.ingest_wan3_provider_generation_evidence")
    def test_wan3_uses_ledger_mapping_without_inventing_redis_task_state(self, adapter):
        self.call_route("wan3", job={"charge_ref_id": "charge-456"}, redis_state=None)
        adapter.assert_called_once_with(
            self.analytics, self.ledger, "charge-456",
            observed_at="2026-12-06T12:00:00Z",
            source="wan3_ledger_task_mapping",
        )

    def test_async_redis_collector_uses_one_exact_get_and_dispatches(self):
        redis = AsyncMock()
        redis.get.return_value = json.dumps(self.state).encode("utf-8")
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot",
            return_value={"inserted": True},
        ) as dispatcher:
            result = __import__("asyncio").run(
                ingest_provider_snapshot_from_redis(
                    self.analytics, self.ledger, redis,
                    route="seedance25", queue_name="seedance25",
                    job=self.job, model="model-x",
                    observed_at="2026-12-06T12:00:00Z",
                )
            )
        self.assertTrue(result["inserted"])
        redis.get.assert_awaited_once_with(
            "astrabot:jobstate:seedance25:job-123"
        )
        redis.set.assert_not_called()
        redis.delete.assert_not_called()
        dispatcher.assert_called_once()

    def test_async_redis_collector_rejects_unknown_route_before_get(self):
        redis = AsyncMock()
        with self.assertRaisesRegex(ValueError, "Unsupported provider evidence route"):
            __import__("asyncio").run(
                ingest_provider_snapshot_from_redis(
                    self.analytics, self.ledger, redis,
                    route="unknown-route", queue_name="seedance25",
                    job=self.job, model="model-x",
                    observed_at="2026-12-06T12:00:00Z",
                )
            )
        redis.get.assert_not_awaited()
        redis.set.assert_not_called()
        redis.delete.assert_not_called()

    def test_async_redis_collector_rejects_key_component_injection_before_get(self):
        for queue_name, job in (
            ("seedance25:other", self.job),
            ("seedance25", {**self.job, "job_id": "job-123:other"}),
        ):
            with self.subTest(queue_name=queue_name, job_id=job["job_id"]):
                redis = AsyncMock()
                with self.assertRaisesRegex(ValueError, "safe Redis key component"):
                    __import__("asyncio").run(
                        ingest_provider_snapshot_from_redis(
                            self.analytics, self.ledger, redis,
                            route="seedance25", queue_name=queue_name,
                            job=job, model="model-x",
                            observed_at="2026-12-06T12:00:00Z",
                        )
                    )
                redis.get.assert_not_awaited()
                redis.set.assert_not_called()
                redis.delete.assert_not_called()

    def test_async_redis_collector_rejects_missing_state_without_dispatch(self):
        redis = AsyncMock()
        redis.get.return_value = None
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot"
        ) as dispatcher:
            with self.assertRaisesRegex(ValueError, "No reliable Redis state"):
                __import__("asyncio").run(
                    ingest_provider_snapshot_from_redis(
                        self.analytics, self.ledger, redis,
                        route="seedance25", queue_name="seedance25",
                        job=self.job, model="model-x",
                        observed_at="2026-12-06T12:00:00Z",
                    )
                )
        dispatcher.assert_not_called()
        redis.set.assert_not_called()
        redis.delete.assert_not_called()

    def test_unknown_route_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            self.call_route("arbitrary-provider")

    def test_missing_job_identifiers_are_rejected_before_adapter(self):
        with self.assertRaisesRegex(ValueError, "job_id and charge_ref_id"):
            self.call_route("seedance25", job={"job_id": "job-only"})

    def test_missing_or_unconfirmed_redis_task_is_rejected(self):
        for state in (None, {}, {"task_id": "task-789", "phase": "provider_submission_started"}):
            with self.subTest(state=state):
                with self.assertRaises(ValueError):
                    self.call_route("seedance25", redis_state=state)

    def test_missing_model_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "model evidence"):
            self.call_route("seedance25", model="", redis_state={"task_id": "t", "phase": "provider_running"})

    def test_missing_observation_timestamp_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "observed_at"):
            ingest_provider_snapshot(
                self.analytics, self.ledger, route="seedance25",
                job=self.job, redis_state=self.state, observed_at=" ",
            )






class NanoBanana3RedisCollectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.analytics = object()
        self.ledger = object()
        self.job = {
            "job_id": "generation-123",
            "generation_id": "generation-123",
            "provider": "nano_banana_3",
            "model": "nano-banana-3",
            "kind": "workspace_image_run",
            "charge_ref_id": "charge-456",
            "charge_reason": "nano_banana_3",
            "charge_tokens": 6,
            "charge_fingerprint": "fingerprint",
            "resolution": "2K",
        }
        self.usage = {
            "provider": "kie", "model": "nano-banana-3",
            "provider_task_id": "kie-task-789", "status": "success",
            "credits_consumed": "6", "usage_unit": "kie_credit",
            "resolution": "2K", "source": "kie_jobs_recordInfo",
            "observed_at": "2026-12-12T10:00:00+00:00",
        }

    async def test_collector_reads_only_two_exact_nb3_keys(self):
        redis = AsyncMock()
        redis.get.side_effect = ["terminal", json.dumps(self.usage).encode("utf-8")]
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot",
            return_value={"inserted": True, "usage_inserted": True},
        ) as dispatcher:
            result = await ingest_provider_snapshot_from_redis(
                self.analytics, self.ledger, redis,
                route="nano_banana_3", queue_name="workspace_nano_banana3",
                job=self.job, observed_at="2026-12-12T10:01:00Z",
            )
        self.assertTrue(result["usage_inserted"])
        self.assertEqual(
            [call.args[0] for call in redis.get.await_args_list],
            [
                "astrabot:nb3:submission:generation-123",
                "astrabot:nb3:provider_usage:generation-123",
            ],
        )
        redis.set.assert_not_called()
        redis.delete.assert_not_called()
        dispatcher.assert_called_once()
        self.assertEqual(dispatcher.call_args.kwargs["redis_state"]["submission_state"], "terminal")

    async def test_collector_rejects_wrong_queue_or_missing_usage(self):
        redis = AsyncMock()
        with self.assertRaisesRegex(ValueError, "queue name"):
            await ingest_provider_snapshot_from_redis(
                self.analytics, self.ledger, redis,
                route="nano_banana_3", queue_name="workspace_image",
                job=self.job, observed_at="2026-12-12T10:01:00Z",
            )
        redis.get.assert_not_awaited()
        redis.get.side_effect = ["terminal", None]
        with self.assertRaisesRegex(ValueError, "provider usage"):
            await ingest_provider_snapshot_from_redis(
                self.analytics, self.ledger, redis,
                route="nano_banana_3", queue_name="workspace_nano_banana3",
                job=self.job, observed_at="2026-12-12T10:01:00Z",
            )
        redis.set.assert_not_called()
        redis.delete.assert_not_called()

class ProviderEvidenceBatchCollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_collector_dispatches_explicit_snapshots(self):
        redis = object()
        snapshots = [
            {
                "route": "seedance25",
                "queue_name": "seedance_queue",
                "job": {"job_id": "job-a", "charge_ref_id": "charge-a"},
                "observed_at": "2026-12-06T12:00:00Z",
            },
            {
                "route": "kling3_kie",
                "queue_name": "kling_queue",
                "job": {"job_id": "job-b", "charge_ref_id": "charge-b"},
                "model": "kling-3",
                "observed_at": "2026-12-06T12:01:00Z",
            },
        ]
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot_from_redis",
            new=AsyncMock(side_effect=[{"inserted": True}, {"inserted": False}]),
        ) as collector:
            result = await ingest_provider_snapshots_batch_from_redis(
                object(), object(), redis, snapshots, max_items=2
            )
        self.assertEqual(result["processed"], 2)
        self.assertEqual(result["imported"], 2)
        self.assertEqual(collector.await_count, 2)
        self.assertEqual(collector.await_args_list[0].kwargs["route"], "seedance25")
        self.assertEqual(collector.await_args_list[1].kwargs["route"], "kling3_kie")

    async def test_batch_collector_retries_only_transient_transport_error(self):
        snapshot = {
            "route": "seedance25",
            "queue_name": "seedance_queue",
            "job": {"job_id": "job-a", "charge_ref_id": "charge-a"},
            "observed_at": "2026-12-06T12:00:00Z",
        }
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot_from_redis",
            new=AsyncMock(side_effect=[TimeoutError(), {"inserted": True}]),
        ) as collector:
            result = await ingest_provider_snapshots_batch_from_redis(
                object(), object(), object(), [snapshot], max_attempts=2
            )
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["results"][0]["attempts"], 2)
        self.assertEqual(collector.await_count, 2)

    async def test_batch_collector_reports_invalid_snapshot_without_retry(self):
        with patch(
            "analytics.provider_evidence_reconciliation.ingest_provider_snapshot_from_redis",
            new=AsyncMock(),
        ) as collector:
            result = await ingest_provider_snapshots_batch_from_redis(
                object(), object(), object(), [{"route": "seedance25"}]
            )
        self.assertEqual(result["rejected"], 1)
        collector.assert_not_awaited()

