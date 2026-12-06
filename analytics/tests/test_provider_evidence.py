import unittest

from analytics.provider_evidence import build_generation_evidence


class ProviderGenerationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.provider_task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": "kie-task-123",
        }
        self.submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": "internal-job-456",
            "charge_ref_id": "ledger-ref-789",
            "charge_reason": "seedance25_video",
        }

    def test_keeps_provider_job_and_ledger_identifiers_distinct(self):
        result = build_generation_evidence(self.provider_task, self.submission)
        self.assertEqual(result["generation_ref"], "kie-task-123")
        self.assertEqual(result["provider_task_id"], "kie-task-123")
        self.assertEqual(result["internal_job_id"], "internal-job-456")
        self.assertEqual(result["charge_ref"], "ledger-ref-789")
        self.assertEqual(result["charge_reason"], "seedance25_video")

    def test_normalizes_provider_and_status(self):
        result = build_generation_evidence(self.provider_task, self.submission)
        self.assertEqual(result["provider"], "kie")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["model"], "Seedance 2.5")

    def test_rejects_missing_or_blank_identity_fields(self):
        for field in ("provider", "model", "status", "provider_task_id"):
            with self.subTest(source="provider_task", field=field):
                record = {**self.provider_task, field: " "}
                with self.assertRaisesRegex(ValueError, field):
                    build_generation_evidence(record, self.submission)
        for field in ("provider", "model", "job_id", "charge_ref_id", "charge_reason"):
            with self.subTest(source="submission", field=field):
                record = {**self.submission, field: " "}
                with self.assertRaisesRegex(ValueError, field):
                    build_generation_evidence(self.provider_task, record)

    def test_rejects_non_mapping_inputs(self):
        with self.assertRaisesRegex(ValueError, "Provider task"):
            build_generation_evidence(None, self.submission)
        with self.assertRaisesRegex(ValueError, "Submission"):
            build_generation_evidence(self.provider_task, None)

    def test_rejects_provider_or_model_mismatch(self):
        for field, value, message in (
            ("provider", "suno", "provider mismatch"),
            ("model", "Kling", "model mismatch"),
        ):
            with self.subTest(field=field):
                task = {**self.provider_task, field: value}
                with self.assertRaisesRegex(ValueError, message):
                    build_generation_evidence(task, self.submission)


if __name__ == "__main__":
    unittest.main()
