import unittest
from unittest.mock import MagicMock, patch

from analytics.provider_evidence_pipeline import (
    ingest_provider_generation_evidence,
    ingest_seedance25_provider_generation_evidence,
)


class ProviderEvidencePipelineTests(unittest.TestCase):
    def setUp(self):
        self.provider_task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": "task-1",
        }
        self.submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": "job-1", "charge_ref_id": "charge-tag-1",
            "charge_reason": "seedance25_video",
        }
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-uuid-1", "seedance25_video", -20,
            {"ref_tag": "charge-tag-1"},
            "2026-01-03T10:00:00Z",
        )]
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def ingest(self, **overrides):
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "provider_task": self.provider_task,
            "submission": self.submission,
            "observed_at": "2026-12-06T10:00:00Z",
            "source": "provider_callback",
        }
        args.update(overrides)
        return ingest_provider_generation_evidence(**args)

    def test_resolves_real_ledger_debit_then_commits_evidence_atomically(self):
        result = self.ingest()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["charge_ref"], "persisted-uuid-1")
        self.assertEqual(result["evidence"]["provider_task_id"], "task-1")
        self.analytics.transaction.assert_called_once_with()
        self.assertEqual(self.analytics.execute.call_count, 1)
        statements = [
            call.args[0] for call in self.ledger_cursor.execute.call_args_list
        ]
        self.assertEqual(statements[0], "SET TRANSACTION READ ONLY")
        self.assertIn("SELECT ref_id, reason, delta_tokens, meta, created_at", statements[2])
        self.assertFalse(any(
            token in " ".join(statements).upper()
            for token in ("INSERT ", "UPDATE ", "DELETE ")
        ))

    def test_rejects_missing_or_ambiguous_ledger_reference_before_write(self):
        for rows in ([], [
            ("uuid-1", "seedance25_video", -20, {"ref_tag": "charge-tag-1"}, "2026-01-03T10:00:00Z"),
            ("uuid-2", "seedance25_video", -20, {"ref_tag": "charge-tag-1"}, "2026-01-03T10:00:00Z"),
        ]):
            with self.subTest(row_count=len(rows)):
                self.ledger_cursor.fetchall.return_value = rows
                with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                    self.ingest()
                self.analytics.execute.assert_not_called()

    def test_rejects_non_debit_or_wrong_reason_before_write(self):
        for reason, delta in (("other_reason", -20), ("seedance25_video", 20)):
            with self.subTest(reason=reason, delta=delta):
                self.ledger_cursor.fetchall.return_value = [(
                    "persisted-uuid-1", reason, delta, {"ref_tag": "charge-tag-1"}, "2026-01-03T10:00:00Z"
                )]
                with self.assertRaises(ValueError):
                    self.ingest()
                self.analytics.execute.assert_not_called()

    def test_rejects_shared_connection_to_prevent_privilege_mixing(self):
        with self.assertRaisesRegex(ValueError, "must be separate"):
            self.ingest(ledger_connection=self.analytics)
        self.analytics.execute.assert_not_called()

    def test_rejects_missing_analytics_transaction(self):
        with self.assertRaisesRegex(ValueError, "transaction connection"):
            self.ingest(analytics_connection=object())
        self.analytics.execute.assert_not_called()

    def test_rejects_invalid_submission_before_ledger_query(self):
        with self.assertRaisesRegex(ValueError, "mapping"):
            self.ingest(submission=None)
        self.ledger_cursor.execute.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_invalid_provider_status_does_not_write_analytics_rows(self):
        task = {**self.provider_task, "status": "not-a-status"}
        with self.assertRaisesRegex(ValueError, "Unsupported provider task status"):
            self.ingest(provider_task=task)
        self.analytics.execute.assert_not_called()


class Veo31FastRelaxUsageEvidenceTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import (
            ingest_veo31_fast_relax_provider_usage_evidence,
        )
        self.ingest = ingest_veo31_fast_relax_provider_usage_evidence
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-veo-uuid",
            "veo31_fast_relax_video",
            -4,
            {
                "ref_tag": "veo-charge-tag",
                "origin": "workspace_video",
                "provider": "veo",
                "model": "Veo 3.1 Fast Relax",
                "resolution": "1080p",
            },
            "2026-12-09T08:00:00Z",
        )]
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call_adapter(self, **overrides):
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "charge_ref_id": "veo-charge-tag",
            "internal_job_id": "veo-job-123",
            "provider_task_id": "kie-veo-task-456",
            "model": "veo3_lite",
            "credits_consumed": 35,
            "resolution": "1080p",
            "observed_at": "2026-12-09T08:05:00Z",
        }
        args.update(overrides)
        return self.ingest(**args)

    def test_imports_provider_success_and_exact_kie_credit_usage(self):
        result = self.call_adapter()
        self.assertTrue(result["inserted"])
        self.assertTrue(result["usage_inserted"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["evidence"]["provider_task_id"], "kie-veo-task-456")
        self.assertEqual(result["usage_evidence"]["usage_quantity"], 35)
        self.assertEqual(result["usage_evidence"]["usage_unit"], "kie_credit")
        self.assertEqual(result["usage_evidence"]["resolution"], "1080p")
        self.analytics.transaction.assert_called_once_with()
        self.assertEqual(self.analytics.execute.call_count, 2)
        generation_sql, generation_params = self.analytics.execute.call_args_list[0].args
        usage_sql, usage_params = self.analytics.execute.call_args_list[1].args
        self.assertIn("persist_provider_generation_evidence", generation_sql)
        self.assertIn("persist_provider_generation_usage_evidence", usage_sql)
        self.assertEqual(generation_params[0:3], ("kie", "veo3_lite", "kie-veo-task-456"))
        self.assertEqual(usage_params[0:5], ("kie", "veo3_lite", "kie-veo-task-456", 35, "kie_credit"))
        ledger_statements = [call.args[0] for call in self.ledger_cursor.execute.call_args_list]
        self.assertEqual(ledger_statements[0], "SET TRANSACTION READ ONLY")
        self.assertFalse(any(
            token in " ".join(ledger_statements).upper()
            for token in ("INSERT ", "UPDATE ", "DELETE ")
        ))

    def test_rejects_mismatched_ledger_provider_or_resolution_before_write(self):
        for field, value in (("provider", "sunoapi"), ("resolution", "720p")):
            with self.subTest(field=field):
                meta = {
                    "ref_tag": "veo-charge-tag", "origin": "workspace_video",
                    "provider": "veo", "model": "Veo 3.1 Fast Relax", "resolution": "1080p",
                }
                meta[field] = value
                self.ledger_cursor.fetchall.return_value = [(
                    "persisted-veo-uuid", "veo31_fast_relax_video", -4, meta,
                    "2026-12-09T08:00:00Z",
                )]
                with self.assertRaises(ValueError):
                    self.call_adapter()
                self.analytics.execute.assert_not_called()

    def test_rejects_invalid_usage_before_ledger_or_analytics_access(self):
        for credits in (-1, True, "35"):
            with self.subTest(credits=credits), self.assertRaises(ValueError):
                self.call_adapter(credits_consumed=credits)
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_rejects_shared_database_connection(self):
        with self.assertRaisesRegex(ValueError, "must be separate"):
            self.call_adapter(ledger_connection=self.analytics)
        self.analytics.execute.assert_not_called()


class Veo31FastRelaxRedisUsageDispatchTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import (
            ingest_veo31_fast_relax_provider_usage_from_redis_state,
        )
        self.ingest = ingest_veo31_fast_relax_provider_usage_from_redis_state
        self.job = {"job_id": "veo-job-123", "charge_ref_id": "veo-charge-tag"}
        self.state = {
            "task_id": "kie-veo-task-456",
            "charge_ref_id": "veo-charge-tag",
            "phase": "completed",
            "terminal": "completed",
            "provider_usage": {
                "provider": "kie",
                "provider_task_id": "kie-veo-task-456",
                "model": "veo3_lite",
                "resolution": "1080p",
                "credits_consumed": 35,
                "unit": "kie_credit",
                "source": "kie_jobs_recordInfo",
                "observed_at": "2026-12-09T08:05:00+00:00",
            },
        }
        self.analytics = MagicMock()
        self.ledger = MagicMock()

    @patch("analytics.provider_evidence_pipeline.ingest_veo31_fast_relax_provider_usage_evidence")
    def test_dispatches_verified_task_usage_from_completed_redis_state(self, adapter):
        adapter.return_value = {"inserted": True, "usage_inserted": True}
        result = self.ingest(
            self.analytics, self.ledger, job=self.job, redis_state=self.state,
            observed_at="2026-12-09T08:05:00+00:00",
        )
        self.assertTrue(result["usage_inserted"])
        adapter.assert_called_once_with(
            self.analytics,
            self.ledger,
            charge_ref_id="veo-charge-tag",
            internal_job_id="veo-job-123",
            provider_task_id="kie-veo-task-456",
            model="veo3_lite",
            credits_consumed=35,
            resolution="1080p",
            observed_at="2026-12-09T08:05:00+00:00",
            source="kie_jobs_recordInfo",
        )

    def test_rejects_task_id_mismatch_or_unconfirmed_state_before_dispatch(self):
        from analytics.provider_evidence_pipeline import ingest_veo31_fast_relax_provider_usage_evidence
        for state in (
            {**self.state, "task_id": "different-task"},
            {**self.state, "phase": "provider_running"},
            {**self.state, "terminal": "failed"},
        ):
            with self.subTest(state=state):
                with patch(
                    "analytics.provider_evidence_pipeline.ingest_veo31_fast_relax_provider_usage_evidence"
                ) as adapter, self.assertRaises(ValueError):
                    self.ingest(
                        self.analytics, self.ledger, job=self.job, redis_state=state,
                        observed_at="2026-12-09T08:10:00Z",
                    )
                adapter.assert_not_called()

    def test_rejects_wrong_native_unit_or_usage_source_before_dispatch(self):
        for usage in (
            {**self.state["provider_usage"], "unit": "USD"},
            {**self.state["provider_usage"], "source": "caller_assertion"},
        ):
            state = {**self.state, "provider_usage": usage}
            with self.subTest(usage=usage):
                with patch(
                    "analytics.provider_evidence_pipeline.ingest_veo31_fast_relax_provider_usage_evidence"
                ) as adapter, self.assertRaises(ValueError):
                    self.ingest(
                        self.analytics, self.ledger, job=self.job, redis_state=state,
                        observed_at="2026-12-09T08:10:00Z",
                    )
                adapter.assert_not_called()

    def test_rejects_missing_or_conflicting_charge_reference(self):
        for job, state in (
            ({**self.job, "charge_ref_id": ""}, {**self.state, "charge_ref_id": ""}),
            (self.job, {**self.state, "charge_ref_id": "other-charge"}),
        ):
            with self.subTest(job=job, state=state):
                with patch(
                    "analytics.provider_evidence_pipeline.ingest_veo31_fast_relax_provider_usage_evidence"
                ) as adapter, self.assertRaises(ValueError):
                    self.ingest(
                        self.analytics, self.ledger, job=job, redis_state=state,
                        observed_at="2026-12-09T08:10:00Z",
                    )
                adapter.assert_not_called()


class Wan3LedgerAdapterTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import ingest_wan3_provider_generation_evidence
        self.ingest_wan3 = ingest_wan3_provider_generation_evidence
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-wan3-uuid", "wan3_video", -35,
            {
                "ref_tag": "wan3-charge-tag",
                "provider": "kie",
                "model": "wan3.0-video",
                "provider_task_id": "kie-task-123",
                "wan3_job_id": "internal-job-456",
            },
            "2026-12-06T09:00:00Z",
        )]
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call_adapter(self, **overrides):
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "charge_ref_id": "wan3-charge-tag",
            "observed_at": "2026-12-06T09:05:00Z",
        }
        args.update(overrides)
        return self.ingest_wan3(**args)

    def test_imports_only_durable_wan3_mapping_and_marks_status_unknown(self):
        result = self.call_adapter()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["provider_task_id"], "kie-task-123")
        self.assertEqual(result["evidence"]["internal_job_id"], "internal-job-456")
        self.assertEqual(result["evidence"]["model"], "wan3.0-video")
        self.assertEqual(result["status"], "unknown")
        self.analytics.transaction.assert_called_once_with()

    def test_rejects_missing_provider_task_mapping_before_analytics_write(self):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-wan3-uuid", "wan3_video", -35,
            {"ref_tag": "wan3-charge-tag", "provider": "kie", "model": "wan3.0-video",
             "wan3_job_id": "internal-job-456"},
            "2026-12-06T09:00:00Z",
        )]
        with self.assertRaisesRegex(ValueError, "provider_task_id"):
            self.call_adapter()
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_provider_or_charge_reason(self):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-wan3-uuid", "wan3_video", -35,
            {"ref_tag": "wan3-charge-tag", "provider": "other", "model": "wan3.0-video",
             "provider_task_id": "kie-task-123", "wan3_job_id": "internal-job-456"},
            "2026-12-06T09:00:00Z",
        )]
        with self.assertRaisesRegex(ValueError, "provider metadata"):
            self.call_adapter()
        self.analytics.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class Seedance25RedisAdapterTests(unittest.TestCase):
    def setUp(self):
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-seedance-uuid", "seedance25_video", -42,
            {"ref_tag": "seedance-charge-tag", "provider_kind": "seedance25"},
            "2026-12-06T09:00:00Z",
        )]
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def ingest(self, **overrides):
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "charge_ref_id": "seedance-charge-tag",
            "internal_job_id": "redis-job-123",
            "provider_task_id": "kie-task-456",
            "model": "seedance25-720p",
            "observed_at": "2026-12-06T09:05:00Z",
        }
        args.update(overrides)
        return ingest_seedance25_provider_generation_evidence(**args)

    def test_joins_redis_task_id_to_original_seedance_debit(self):
        result = self.ingest()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["provider_task_id"], "kie-task-456")
        self.assertEqual(result["evidence"]["internal_job_id"], "redis-job-123")
        self.assertEqual(result["evidence"]["charge_ref"], "persisted-seedance-uuid")
        self.assertEqual(result["status"], "unknown")
        self.analytics.transaction.assert_called_once_with()

    def test_rejects_missing_redis_task_id_before_ledger_lookup(self):
        with self.assertRaisesRegex(ValueError, "provider_task_id"):
            self.ingest(provider_task_id="")
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_rejects_non_seedance_ledger_metadata_before_analytics_write(self):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-seedance-uuid", "seedance25_video", -42,
            {"ref_tag": "seedance-charge-tag", "provider_kind": "other"},
            "2026-12-06T09:00:00Z",
        )]
        with self.assertRaisesRegex(ValueError, "provider metadata"):
            self.ingest()
        self.analytics.execute.assert_not_called()

    def test_rejects_shared_database_connection(self):
        with self.assertRaisesRegex(ValueError, "must be separate"):
            self.ingest(ledger_connection=self.analytics)
        self.analytics.execute.assert_not_called()


class KlingRedisAdapterTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import (
            ingest_kling3_kie_provider_generation_evidence,
            ingest_kling3_turbo_provider_generation_evidence,
        )
        self.ingest_kling3 = ingest_kling3_kie_provider_generation_evidence
        self.ingest_turbo = ingest_kling3_turbo_provider_generation_evidence
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call(self, adapter, reason, meta, model):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-kling-uuid", reason, -50,
            {"ref_tag": "kling-charge-tag", **meta},
            "2026-12-06T09:00:00Z",
        )]
        return adapter(
            self.analytics,
            self.ledger,
            charge_ref_id="kling-charge-tag",
            internal_job_id="redis-job-123",
            provider_task_id="kie-task-456",
            model=model,
            observed_at="2026-12-06T09:05:00Z",
        )

    def test_imports_kling3_kie_redis_mapping_as_unknown(self):
        result = self.call(
            self.ingest_kling3,
            "kling3_kie_create",
            {"provider": "kie", "model": "Kling 3.0 - New"},
            "Kling 3.0 - New",
        )
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["provider_task_id"], "kie-task-456")
        self.assertEqual(result["evidence"]["internal_job_id"], "redis-job-123")
        self.assertEqual(result["evidence"]["charge_ref"], "persisted-kling-uuid")
        self.assertEqual(result["status"], "unknown")

    def test_imports_kling3_turbo_redis_mapping_as_unknown(self):
        result = self.call(
            self.ingest_turbo,
            "kling3_turbo_create",
            {"provider_model": "kling-3.0-turbo", "model": "Kling 3.0 Turbo"},
            "Kling 3.0 Turbo",
        )
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["provider_task_id"], "kie-task-456")
        self.assertEqual(result["status"], "unknown")

    def test_rejects_wrong_charge_reason_before_analytics_write(self):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-kling-uuid", "other_reason", -50,
            {"ref_tag": "kling-charge-tag", "provider": "kie", "model": "Kling 3.0 - New"},
            "2026-12-06T09:00:00Z",
        )]
        with self.assertRaisesRegex(ValueError, "reason does not match"):
            self.ingest_kling3(
                self.analytics, self.ledger,
                charge_ref_id="kling-charge-tag",
                internal_job_id="redis-job-123",
                provider_task_id="kie-task-456",
                model="Kling 3.0 - New",
                observed_at="2026-12-06T09:05:00Z",
            )
        self.analytics.execute.assert_not_called()

    def test_rejects_model_mismatch_before_analytics_write(self):
        with self.assertRaisesRegex(ValueError, "model does not match"):
            self.call(
                self.ingest_turbo,
                "kling3_turbo_create",
                {"provider_model": "kling-3.0-turbo", "model": "Kling 3.0 Turbo"},
                "Kling 3.0",
            )
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_kie_provider_identity(self):
        with self.assertRaisesRegex(ValueError, "provider/model metadata"):
            self.call(
                self.ingest_kling3,
                "kling3_kie_create",
                {"provider": "another-provider", "model": "Kling 3.0 - New"},
                "Kling 3.0 - New",
            )
        self.analytics.execute.assert_not_called()

    def test_rejects_missing_redis_task_id_before_ledger_lookup(self):
        with self.assertRaisesRegex(ValueError, "provider_task_id"):
            self.ingest_turbo(
                self.analytics, self.ledger,
                charge_ref_id="kling-charge-tag",
                internal_job_id="redis-job-123",
                provider_task_id=" ",
                model="Kling 3.0 Turbo",
                observed_at="2026-12-06T09:05:00Z",
            )
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()


class SunoApiWorkspaceMusicAdapterTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import (
            ingest_sunoapi_workspace_music_provider_generation_evidence,
        )
        self.ingest_sunoapi = ingest_sunoapi_workspace_music_provider_generation_evidence
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call_adapter(self, *, meta=None, reason="workspace_music", **overrides):
        ledger_meta = {
            "ref_tag": "music-charge-tag",
            "origin": "workspace_music",
            "ai": "suno",
            "backend": "sunoapi",
        }
        if meta is not None:
            ledger_meta.update(meta)
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-music-uuid", reason, -2,
            ledger_meta, "2026-12-06T09:00:00Z",
        )]
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "charge_ref_id": "music-charge-tag",
            "internal_job_id": "music-job-123",
            "provider_task_id": "suno-task-456",
            "model": "V5",
            "observed_at": "2026-12-06T09:05:00Z",
        }
        args.update(overrides)
        return self.ingest_sunoapi(**args)

    def test_imports_sunoapi_redis_mapping_with_unknown_status(self):
        result = self.call_adapter()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["evidence"]["provider"], "sunoapi")
        self.assertEqual(result["evidence"]["provider_task_id"], "suno-task-456")
        self.assertEqual(result["evidence"]["internal_job_id"], "music-job-123")
        self.assertEqual(result["evidence"]["charge_ref"], "persisted-music-uuid")
        self.assertEqual(result["evidence"]["model"], "V5")

    def test_rejects_wrong_backend_before_analytics_write(self):
        with self.assertRaisesRegex(ValueError, "backend selection"):
            self.call_adapter(meta={"backend": "piapi"})
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_ai_before_analytics_write(self):
        with self.assertRaisesRegex(ValueError, "AI metadata"):
            self.call_adapter(meta={"ai": "udio"})
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_charge_reason_before_analytics_write(self):
        with self.assertRaisesRegex(ValueError, "reason does not match"):
            self.call_adapter(reason="workspace_music_refund")
        self.analytics.execute.assert_not_called()

    def test_rejects_missing_task_id_before_ledger_lookup(self):
        with self.assertRaisesRegex(ValueError, "provider_task_id"):
            self.call_adapter(provider_task_id=" ")
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_rejects_shared_connections(self):
        with self.assertRaisesRegex(ValueError, "must be separate"):
            self.call_adapter(ledger_connection=self.analytics)
        self.analytics.execute.assert_not_called()


    def test_accepts_auto_charge_when_redis_confirms_sunoapi_backend(self):
        result = self.call_adapter(meta={"backend": "auto"})
        self.assertTrue(result["inserted"])
        self.assertEqual(result["evidence"]["provider"], "sunoapi")

    def test_rejects_mismatched_redis_backend_before_ledger_lookup(self):
        with self.assertRaisesRegex(ValueError, "Redis task backend"):
            self.call_adapter(provider_backend="piapi")
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()


class PiApiWorkspaceMusicAdapterTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import (
            ingest_piapi_workspace_music_provider_generation_evidence,
        )
        self.ingest_piapi = ingest_piapi_workspace_music_provider_generation_evidence
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call_adapter(self, *, meta=None, reason="workspace_music", **overrides):
        ledger_meta = {
            "ref_tag": "piapi-music-charge-tag",
            "origin": "workspace_music",
            "ai": "suno",
            "backend": "auto",
        }
        if meta is not None:
            ledger_meta.update(meta)
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-piapi-music-uuid", reason, -2,
            ledger_meta, "2026-12-06T09:00:00Z",
        )]
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "charge_ref_id": "piapi-music-charge-tag",
            "internal_job_id": "music-job-piapi-123",
            "provider_task_id": "piapi-task-456",
            "model": "V5",
            "observed_at": "2026-12-06T09:05:00Z",
        }
        args.update(overrides)
        return self.ingest_piapi(**args)

    def test_imports_piapi_task_from_auto_charge(self):
        result = self.call_adapter()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["evidence"]["provider"], "piapi")
        self.assertEqual(result["evidence"]["provider_task_id"], "piapi-task-456")
        self.assertEqual(result["evidence"]["internal_job_id"], "music-job-piapi-123")
        self.assertEqual(result["evidence"]["charge_ref"], "persisted-piapi-music-uuid")

    def test_rejects_wrong_redis_backend(self):
        with self.assertRaisesRegex(ValueError, "Redis task backend"):
            self.call_adapter(provider_backend="sunoapi")
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_ledger_backend_selection(self):
        with self.assertRaisesRegex(ValueError, "backend selection"):
            self.call_adapter(meta={"backend": "sunoapi"})
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_ai(self):
        with self.assertRaisesRegex(ValueError, "AI metadata"):
            self.call_adapter(meta={"ai": "udio"})
        self.analytics.execute.assert_not_called()

    def test_rejects_wrong_charge_reason_before_analytics_write(self):
        with self.assertRaisesRegex(ValueError, "reason does not match"):
            self.call_adapter(reason="workspace_music_refund")
        self.analytics.execute.assert_not_called()

    def test_rejects_missing_task_id_before_ledger_lookup(self):
        with self.assertRaisesRegex(ValueError, "provider_task_id"):
            self.call_adapter(provider_task_id=" ")
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()


class WorkspaceMusicRedisDispatcherTests(unittest.TestCase):
    def setUp(self):
        from analytics.provider_evidence_pipeline import ingest_workspace_music_redis_state
        self.ingest = ingest_workspace_music_redis_state
        self.analytics = MagicMock()
        self.ledger = MagicMock()
        self.job = {
            "job_id": "music-job-123",
            "generation_id": "generation-456",
            "charge_ref_id": "charge-ref-789",
            "payload": {"ai": "suno", "model": "V5"},
        }
        self.state = {
            "task_id": "provider-task-abc",
            "backend": "sunoapi",
            "phase": "provider_running",
        }

    @patch("analytics.provider_evidence_pipeline.ingest_sunoapi_workspace_music_provider_generation_evidence")
    def test_dispatches_sunoapi_from_durable_redis_state(self, adapter):
        adapter.return_value = {"inserted": True, "status": "unknown"}
        result = self.ingest(
            self.analytics, self.ledger, job=self.job, redis_state=self.state,
            model="V5", observed_at="2026-12-06T10:00:00Z",
        )
        self.assertTrue(result["inserted"])
        adapter.assert_called_once()
        args, kwargs = adapter.call_args
        self.assertEqual(args, (self.analytics, self.ledger))
        self.assertEqual(kwargs["provider_task_id"], "provider-task-abc")
        self.assertEqual(kwargs["internal_job_id"], "music-job-123")
        self.assertEqual(kwargs["charge_ref_id"], "charge-ref-789")
        self.assertEqual(kwargs["provider_backend"], "sunoapi")

    @patch("analytics.provider_evidence_pipeline.ingest_piapi_workspace_music_provider_generation_evidence")
    def test_dispatches_piapi_when_redis_backend_is_piapi(self, adapter):
        adapter.return_value = {"inserted": True, "status": "unknown"}
        state = {**self.state, "backend": "piapi"}
        result = self.ingest(
            self.analytics, self.ledger, job=self.job, redis_state=state,
            model="V5", observed_at="2026-12-06T10:00:00Z",
        )
        self.assertTrue(result["inserted"])
        adapter.assert_called_once()
        self.assertEqual(adapter.call_args.kwargs["provider_backend"], "piapi")

    def test_rejects_submission_started_without_durable_task_id(self):
        state = {**self.state, "task_id": "", "phase": "provider_submission_started"}
        with self.assertRaisesRegex(ValueError, "no provider task ID"):
            self.ingest(
                self.analytics, self.ledger, job=self.job, redis_state=state,
                model="V5", observed_at="2026-12-06T10:00:00Z",
            )

    def test_rejects_nonterminal_or_review_state(self):
        state = {**self.state, "phase": "review_required"}
        with self.assertRaisesRegex(ValueError, "not a confirmed provider submission"):
            self.ingest(
                self.analytics, self.ledger, job=self.job, redis_state=state,
                model="V5", observed_at="2026-12-06T10:00:00Z",
            )

    def test_rejects_wrong_ai_and_unknown_backend(self):
        with self.assertRaisesRegex(ValueError, "AI selection"):
            self.ingest(
                self.analytics, self.ledger,
                job={**self.job, "payload": {"ai": "udio"}},
                redis_state=self.state, model="V5",
                observed_at="2026-12-06T10:00:00Z",
            )
        with self.assertRaisesRegex(ValueError, "backend is unsupported"):
            self.ingest(
                self.analytics, self.ledger, job=self.job,
                redis_state={**self.state, "backend": "unknown"},
                model="V5", observed_at="2026-12-06T10:00:00Z",
            )
