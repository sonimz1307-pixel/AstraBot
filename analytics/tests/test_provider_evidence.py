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



    def test_preserves_uuid_ledger_reference_verbatim(self):
        submission = {
            **self.submission,
            "charge_ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
        }
        result = build_generation_evidence(self.provider_task, submission)
        self.assertEqual(
            result["charge_ref"],
            "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
        )

    def test_preserves_non_uuid_source_tag_without_claiming_ledger_match(self):
        submission = {
            **self.submission,
            "charge_ref_id": "caller-supplied-tag-not-ledger-uuid",
        }
        result = build_generation_evidence(self.provider_task, submission)
        # Reconciliation must match this tag against a persisted ledger row's
        # meta.ref_tag; normalization alone cannot establish that relationship.
        self.assertEqual(
            result["charge_ref"],
            "caller-supplied-tag-not-ledger-uuid",
        )


    def test_builds_evidence_only_after_matching_persisted_ledger_row(self):
        from analytics.provider_evidence import build_generation_evidence_from_ledger
        ledger_row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": "ledger-charge-tag"},
        }
        submission = {**self.submission, "charge_ref_id": "ledger-charge-tag"}
        result = build_generation_evidence_from_ledger(
            self.provider_task, submission, ledger_row
        )
        self.assertEqual(result["charge_ref"], ledger_row["ref_id"])

    def test_rejects_generation_join_when_ledger_row_does_not_match(self):
        from analytics.provider_evidence import build_generation_evidence_from_ledger
        ledger_row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": "different-charge"},
        }
        with self.assertRaisesRegex(ValueError, "does not match"):
            build_generation_evidence_from_ledger(
                self.provider_task, self.submission, ledger_row
            )

if __name__ == "__main__":
    unittest.main()
