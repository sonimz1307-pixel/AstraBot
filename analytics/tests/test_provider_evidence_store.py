import unittest
from decimal import Decimal
from unittest.mock import Mock

from analytics.provider_evidence_store import (
    EvidenceConflictError,
    persist_generation_evidence,
    persist_generation_usage_evidence,
)


class ProviderEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": "task-1",
        }
        self.submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": "job-1", "charge_ref_id": "charge-1",
            "charge_reason": "seedance25_video",
        }
        self.ledger_row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": "charge-1"},
            "created_at": "2026-01-03T10:00:00Z",
        }
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)

    def call_store(self, *, conn_marker=True, task=None, observed_at="2026-01-01T10:00:00Z", source="provider_callback"):
        conn = self.conn if conn_marker else object()
        return persist_generation_evidence(
            conn, self.task if task is None else task, self.submission,
            ledger_row=self.ledger_row, observed_at=observed_at, source=source,
        )

    def test_calls_only_guarded_database_function(self):
        result = self.call_store()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["status"], "success")
        self.conn.execute.assert_called_once()
        sql, params = self.conn.execute.call_args.args
        self.assertIn("persist_provider_generation_evidence", sql)
        self.assertEqual(len(params), 10)
        self.assertEqual(params[0:6], (
            "kie", "Seedance 2.5", "task-1", "job-1",
            "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11", "seedance25_video",
        ))
        self.assertEqual(params[6], "2026-01-03T10:00:00Z")
        self.assertEqual(params[8], "2026-01-01T10:00:00Z")

    def test_identical_replay_is_idempotent(self):
        self.conn.execute.return_value.fetchone.return_value = (False,)
        result = self.call_store()
        self.assertFalse(result["inserted"])
        self.conn.execute.assert_called_once()

    def test_conflicting_replay_is_rejected_by_database_function(self):
        self.conn.execute.side_effect = RuntimeError(
            "ERROR: Provider task or token charge identity conflicts with stored evidence"
        )
        with self.assertRaises(EvidenceConflictError):
            self.call_store()
        self.conn.execute.assert_called_once()

    def test_unknown_status_is_rejected_before_database_write(self):
        task = {**self.task, "status": "mystery"}
        with self.assertRaisesRegex(ValueError, "Unsupported provider task status"):
            self.call_store(task=task)
        self.conn.execute.assert_not_called()

    def test_missing_database_connection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "connection"):
            self.call_store(conn_marker=False)
        self.conn.execute.assert_not_called()

    def test_missing_observation_metadata_is_rejected(self):
        for observed_at, source in ((None, "callback"), ("2026-01-01T10:00:00Z", " ")):
            with self.subTest(observed_at=observed_at, source=source):
                with self.assertRaises(ValueError):
                    self.call_store(observed_at=observed_at, source=source)
        self.conn.execute.assert_not_called()


class ProviderUsageEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)

    def call_store(self, **overrides):
        args = {
            "provider": "kie",
            "model": "veo3_lite",
            "provider_task_id": "kie-task-123",
            "usage_quantity": 35,
            "usage_unit": "kie_credit",
            "resolution": "1080p",
            "observed_at": "2026-12-09T08:05:00Z",
            "source": "kie_jobs_recordInfo",
        }
        args.update(overrides)
        return persist_generation_usage_evidence(self.conn, **args)

    def test_calls_only_guarded_provider_usage_function(self):
        result = self.call_store()
        self.assertTrue(result["inserted"])
        self.assertEqual(result["usage_evidence"]["usage_quantity"], Decimal("35"))
        self.conn.execute.assert_called_once()
        sql, params = self.conn.execute.call_args.args
        self.assertIn("persist_provider_generation_usage_evidence", sql)
        self.assertEqual(params[0:5], ("kie", "veo3_lite", "kie-task-123", Decimal("35"), "kie_credit"))
        self.assertEqual(params[5], "1080p")

    def test_identical_replay_is_idempotent(self):
        self.conn.execute.return_value.fetchone.return_value = (False,)
        result = self.call_store()
        self.assertFalse(result["inserted"])

    def test_rejects_invalid_quantity_and_normalization_before_write(self):
        for quantity in (-1, True, "NaN", "Infinity"):
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                self.call_store(usage_quantity=quantity)
        for provider, unit in (("KIE", "kie_credit"), ("kie", "KIE_CREDIT")):
            with self.subTest(provider=provider, unit=unit), self.assertRaises(ValueError):
                self.call_store(provider=provider, usage_unit=unit)
        self.conn.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
