import unittest
from unittest.mock import MagicMock

from analytics.provider_evidence_pipeline import (
    ingest_nano_banana_3_provider_usage_evidence,
    ingest_nano_banana_3_provider_usage_from_redis_state,
)


def valid_job():
    return {
        "job_id": "generation-123",
        "generation_id": "generation-123",
        "provider": "nano_banana_3",
        "model": "nano-banana-3",
        "kind": "workspace_image_run",
        "charge_ref_id": "charge-tag-456",
        "billing_user_id": 42,
        "charge_reason": "nano_banana_3",
        "charge_tokens": 6,
        "charge_fingerprint": "request-fingerprint",
        "resolution": "2K",
    }


def valid_usage():
    return {
        "provider": "kie",
        "model": "nano-banana-3",
        "provider_task_id": "kie-task-789",
        "status": "success",
        "credits_consumed": "6",
        "usage_unit": "kie_credit",
        "resolution": "2K",
        "observed_at": "2026-12-12T10:00:00+00:00",
        "source": "kie_jobs_recordInfo",
    }


class NanoBanana3ProviderUsageEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.ledger = MagicMock()
        self.ledger_cursor = self.ledger.cursor.return_value.__enter__.return_value
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-charge-uuid", "nano_banana_3", -6,
            {
                "ref_tag": "charge-tag-456",
                "provider": "kie",
                "model": "nano-banana-3",
                "origin": "workspace_image",
                "resolution": "2K",
                "request_fingerprint": "request-fingerprint",
            },
            "2026-12-12T09:00:00Z", 42,
        )]
        self.analytics = MagicMock()
        self.analytics.execute.return_value.fetchone.return_value = (True,)

    def call_adapter(self, **overrides):
        args = {
            "analytics_connection": self.analytics,
            "ledger_connection": self.ledger,
            "job": valid_job(),
            "usage": valid_usage(),
            "observed_at": "2026-12-12T10:01:00+00:00",
        }
        args.update(overrides)
        return ingest_nano_banana_3_provider_usage_evidence(**args)

    def test_persists_verified_task_and_exact_native_kie_credits(self):
        result = self.call_adapter()
        self.assertTrue(result["inserted"])
        self.assertTrue(result["usage_inserted"])
        self.assertEqual(result["usage_quantity"], "6")
        self.assertEqual(result["usage_unit"], "kie_credit")
        self.assertIsNone(result["provider_cost_rub"])
        self.assertEqual(self.ledger_cursor.execute.call_args_list[2].args[0].split("SELECT")[1].split("FROM")[0].strip(),
                         "ref_id, reason, delta_tokens, meta, created_at, telegram_user_id")
        self.assertEqual(self.analytics.execute.call_count, 2)
        generation_sql, generation_params = self.analytics.execute.call_args_list[0].args
        usage_sql, usage_params = self.analytics.execute.call_args_list[1].args
        self.assertIn("persist_provider_generation_evidence", generation_sql)
        self.assertIn("persist_provider_generation_usage_evidence", usage_sql)
        self.assertEqual(generation_params[0:6], (
            "kie", "nano-banana-3", "kie-task-789", "generation-123",
            "persisted-charge-uuid", "nano_banana_3",
        ))
        self.assertEqual(usage_params[0:5], (
            "kie", "nano-banana-3", "kie-task-789", 6, "kie_credit",
        ))
        ledger_statements = [call.args[0] for call in self.ledger_cursor.execute.call_args_list]
        self.assertEqual(ledger_statements[0], "SET TRANSACTION READ ONLY")
        self.assertFalse(any(
            token in " ".join(ledger_statements).upper()
            for token in ("INSERT ", "UPDATE ", "DELETE ")
        ))

    def test_missing_provider_credits_keeps_cost_unknown_and_records_task_only(self):
        usage = {**valid_usage(), "credits_consumed": None}
        result = self.call_adapter(usage=usage)
        self.assertTrue(result["inserted"])
        self.assertIsNone(result["usage_inserted"])
        self.assertIsNone(result["usage_quantity"])
        self.assertEqual(self.analytics.execute.call_count, 1)

    def test_rejects_mismatched_original_ledger_metadata_before_write(self):
        for field, value in (
            ("provider", "other"),
            ("model", "other-model"),
            ("origin", "telegram"),
            ("resolution", "4K"),
            ("request_fingerprint", "different"),
        ):
            with self.subTest(field=field):
                self.setUp()
                row = list(self.ledger_cursor.fetchall.return_value[0])
                row[3] = {**row[3], field: value}
                self.ledger_cursor.fetchall.return_value = [tuple(row)]
                with self.assertRaises(ValueError):
                    self.call_adapter()
                self.analytics.execute.assert_not_called()

    def test_rejects_mismatched_token_debit_before_write(self):
        self.ledger_cursor.fetchall.return_value = [(
            "persisted-charge-uuid", "nano_banana_3", -7,
            {
                "ref_tag": "charge-tag-456", "provider": "kie",
                "model": "nano-banana-3", "origin": "workspace_image",
                "resolution": "2K", "request_fingerprint": "request-fingerprint",
            }, "2026-12-12T09:00:00Z", 42,
        )]
        with self.assertRaisesRegex(ValueError, "debit amount"):
            self.call_adapter()
        self.analytics.execute.assert_not_called()

    def test_rejects_invalid_provider_usage_before_ledger_access(self):
        for field, value in (
            ("credits_consumed", True), ("credits_consumed", -1),
            ("credits_consumed", "NaN"), ("credits_consumed", "Infinity"),
            ("provider_task_id", ""), ("usage_unit", "USD"),
            ("status", "failed"), ("source", "caller_assertion"),
        ):
            with self.subTest(field=field, value=value):
                self.setUp()
                with self.assertRaises(ValueError):
                    self.call_adapter(usage={**valid_usage(), field: value})
                self.ledger.cursor.assert_not_called()
                self.analytics.execute.assert_not_called()


    def test_rejects_timezone_naive_timestamps_and_unstorable_credit_precision(self):
        for usage, observed_at in (
            ({**valid_usage(), "observed_at": "2026-12-12T10:00:00"}, "2026-12-12T10:01:00Z"),
            ({**valid_usage(), "credits_consumed": "0.0000001"}, "2026-12-12T10:01:00Z"),
            ({**valid_usage(), "credits_consumed": "1000000000000"}, "2026-12-12T10:01:00Z"),
            (valid_usage(), "2026-12-12T10:01:00"),
        ):
            with self.subTest(usage=usage, observed_at=observed_at), self.assertRaises(ValueError):
                self.call_adapter(usage=usage, observed_at=observed_at)
        self.ledger.cursor.assert_not_called()
        self.analytics.execute.assert_not_called()

    def test_rejects_shared_connections(self):
        with self.assertRaisesRegex(ValueError, "must be separate"):
            self.call_adapter(ledger_connection=self.analytics)
        self.analytics.execute.assert_not_called()


class NanoBanana3RedisStateAdapterTests(unittest.TestCase):
    def setUp(self):
        self.analytics = object()
        self.ledger = object()
        self.job = valid_job()
        self.state = {
            "submission_state": "terminal",
            "provider_usage": valid_usage(),
        }

    def test_accepts_completed_submission_with_matching_usage(self):
        with patch_adapter() as adapter:
            adapter.return_value = {"inserted": True, "usage_inserted": True}
            result = ingest_nano_banana_3_provider_usage_from_redis_state(
                self.analytics, self.ledger, job=self.job,
                redis_state=self.state, observed_at="2026-12-12T10:01:00Z",
            )
        self.assertTrue(result["usage_inserted"])
        adapter.assert_called_once()

    def test_accepts_saved_task_fence_only_when_task_ids_match(self):
        state = {**self.state, "submission_state": "task:kie-task-789"}
        with patch_adapter() as adapter:
            ingest_nano_banana_3_provider_usage_from_redis_state(
                self.analytics, self.ledger, job=self.job,
                redis_state=state, observed_at="2026-12-12T10:01:00Z",
            )
        adapter.assert_called_once()

    def test_rejects_wrong_task_or_nonterminal_submission_state(self):
        for state in (
            {**self.state, "submission_state": "task:other-task"},
            {**self.state, "submission_state": "submitting"},
            {**self.state, "submission_state": "failed:kie-task-789"},
        ):
            with self.subTest(state=state):
                with patch_adapter() as adapter:
                    with self.assertRaises(ValueError):
                        ingest_nano_banana_3_provider_usage_from_redis_state(
                            self.analytics, self.ledger, job=self.job,
                            redis_state=state, observed_at="2026-12-12T10:01:00Z",
                        )
                    adapter.assert_not_called()


def patch_adapter():
    from unittest.mock import patch
    return patch("analytics.provider_evidence_pipeline.ingest_nano_banana_3_provider_usage_evidence")


if __name__ == "__main__":
    unittest.main()
