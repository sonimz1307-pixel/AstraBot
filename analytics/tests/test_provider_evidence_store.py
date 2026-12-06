import unittest
from unittest.mock import Mock

from analytics.provider_evidence_store import (
    EvidenceConflictError,
    persist_generation_evidence,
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
        }
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (1,)

    def test_inserts_mapping_and_status_event(self):
        result = persist_generation_evidence(
            self.conn, self.task, self.submission, ledger_row=self.ledger_row,
            observed_at="2026-01-01T10:00:00Z", source="provider_callback",
        )
        self.assertTrue(result["inserted"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.conn.execute.call_count, 2)
        insert_sql = self.conn.execute.call_args_list[0].args[0]
        self.assertIn("ON CONFLICT DO NOTHING", insert_sql)
        status_sql = self.conn.execute.call_args_list[1].args[0]
        self.assertIn("provider_generation_status_events", status_sql)

    def test_identical_replay_is_idempotent(self):
        self.conn.execute.return_value.fetchone.return_value = None
        self.conn.execute.return_value.fetchall.return_value = [
            ("kie", "Seedance 2.5", "task-1", "job-1",
             "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11", "seedance25_video")
        ]
        result = persist_generation_evidence(
            self.conn, self.task, self.submission, ledger_row=self.ledger_row,
            observed_at="2026-01-01T10:00:00Z", source="provider_callback",
        )
        self.assertFalse(result["inserted"])
        self.assertEqual(self.conn.execute.call_count, 3)

    def test_conflicting_replay_is_rejected(self):
        self.conn.execute.return_value.fetchone.return_value = None
        self.conn.execute.return_value.fetchall.return_value = [
            ("kie", "Kling", "task-1", "job-1",
             "charge-1", "seedance25_video")
        ]
        with self.assertRaises(EvidenceConflictError):
            persist_generation_evidence(
                self.conn, self.task, self.submission, ledger_row=self.ledger_row,
                observed_at="2026-01-01T10:00:00Z", source="provider_callback",
            )
        self.assertEqual(self.conn.execute.call_count, 2)

    def test_charge_reference_reuse_with_different_reason_is_rejected(self):
        self.conn.execute.return_value.fetchone.return_value = None
        self.conn.execute.return_value.fetchall.return_value = [
            ("kie", "Seedance 2.5", "task-old", "job-old",
             "charge-1", "kling3_kie_create")
        ]
        with self.assertRaises(EvidenceConflictError):
            persist_generation_evidence(
                self.conn, self.task, self.submission, ledger_row=self.ledger_row,
                observed_at="2026-01-01T10:00:00Z", source="provider_callback",
            )

    def test_unknown_status_is_rejected_before_database_write(self):
        task = {**self.task, "status": "mystery"}
        with self.assertRaisesRegex(ValueError, "status"):
            persist_generation_evidence(
                self.conn, task, self.submission, ledger_row=self.ledger_row,
                observed_at="2026-01-01T10:00:00Z", source="provider_callback",
            )
        self.conn.execute.assert_not_called()

    def test_missing_database_connection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "connection"):
            persist_generation_evidence(
                None, self.task, self.submission, ledger_row=self.ledger_row,
                observed_at="2026-01-01T10:00:00Z", source="provider_callback",
            )

    def test_missing_observation_metadata_is_rejected(self):
        for kwargs in (
            {"ledger_row": self.ledger_row, "observed_at": None, "source": "callback"},
            {"ledger_row": self.ledger_row, "observed_at": "2026-01-01T10:00:00Z", "source": " "},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    persist_generation_evidence(
                        self.conn, self.task, self.submission, **kwargs
                    )
        self.conn.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
