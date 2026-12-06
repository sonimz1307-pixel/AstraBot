import unittest

from analytics.provider_evidence import build_generation_evidence


class ProviderGenerationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.record = {
            "provider": "KIE",
            "model": "Seedance 2.5",
            "status": "SUCCESS",
            "provider_task_id": "kie-task-123",
            "job_id": "internal-job-456",
            "charge_ref_id": "ledger-ref-789",
            "charge_reason": "seedance25_video",
        }

    def test_keeps_provider_job_and_ledger_identifiers_distinct(self):
        result = build_generation_evidence(self.record)
        self.assertEqual(result["generation_ref"], "kie-task-123")
        self.assertEqual(result["provider_task_id"], "kie-task-123")
        self.assertEqual(result["internal_job_id"], "internal-job-456")
        self.assertEqual(result["charge_ref"], "ledger-ref-789")
        self.assertEqual(result["charge_reason"], "seedance25_video")

    def test_normalizes_provider_and_status(self):
        result = build_generation_evidence(self.record)
        self.assertEqual(result["provider"], "kie")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["model"], "Seedance 2.5")

    def test_rejects_missing_or_blank_identity_fields(self):
        for field in (
            "provider", "model", "status", "provider_task_id",
            "job_id", "charge_ref_id", "charge_reason",
        ):
            with self.subTest(field=field):
                record = {**self.record, field: " "}
                with self.assertRaisesRegex(ValueError, field):
                    build_generation_evidence(record)

    def test_rejects_non_mapping_input(self):
        with self.assertRaisesRegex(ValueError, "mapping"):
            build_generation_evidence(None)


if __name__ == "__main__":
    unittest.main()
