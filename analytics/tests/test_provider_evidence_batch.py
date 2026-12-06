import unittest
from unittest.mock import Mock

from analytics.provider_evidence_batch import reconcile_provider_evidence_batch


class ProviderEvidenceBatchTests(unittest.TestCase):
    def test_imports_each_snapshot_once_when_successful(self):
        importer = Mock(side_effect=[{"inserted": True}, {"inserted": False}])
        result = reconcile_provider_evidence_batch(
            [{"id": "a"}, {"id": "b"}], importer
        )
        self.assertEqual((result["processed"], result["imported"]), (2, 2))
        self.assertEqual([x["attempts"] for x in result["results"]], [1, 1])

    def test_retries_only_transient_errors(self):
        importer = Mock(side_effect=[TimeoutError(), {"inserted": True}])
        retries = []
        result = reconcile_provider_evidence_batch(
            [{"id": "a"}], importer,
            on_retry=lambda snapshot, attempt, error: retries.append(
                (snapshot["id"], attempt, type(error))
            ),
        )
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["results"][0]["attempts"], 2)
        self.assertEqual(retries, [("a", 1, TimeoutError)])

    def test_permanent_validation_error_is_not_retried(self):
        importer = Mock(side_effect=ValueError("invalid evidence"))
        result = reconcile_provider_evidence_batch([{"id": "a"}], importer)
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(result["results"][0]["attempts"], 1)
        importer.assert_called_once()

    def test_retry_exhaustion_is_reported_without_dropping_item(self):
        importer = Mock(side_effect=ConnectionError())
        result = reconcile_provider_evidence_batch(
            [{"id": "a"}], importer, max_attempts=2
        )
        self.assertEqual(result["retry_exhausted"], 1)
        self.assertEqual(result["results"][0]["attempts"], 2)

    def test_batch_is_bounded(self):
        importer = Mock(return_value={"inserted": True})
        result = reconcile_provider_evidence_batch(
            ({"id": str(i)} for i in range(10)), importer, max_items=3
        )
        self.assertEqual(result["processed"], 3)
        self.assertTrue(result["truncated"])
        self.assertEqual(importer.call_count, 3)

    def test_invalid_snapshots_are_reported(self):
        result = reconcile_provider_evidence_batch(
            [None, {"id": "ok"}], lambda snapshot: {"inserted": True}
        )
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(result["imported"], 1)

    def test_configuration_is_validated(self):
        for kwargs in ({"max_items": 0}, {"max_attempts": 0},
                       {"retryable_exceptions": (ValueError(),)}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    reconcile_provider_evidence_batch([], lambda x: None, **kwargs)


if __name__ == "__main__":
    unittest.main()
