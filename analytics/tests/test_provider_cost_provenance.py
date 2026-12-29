import unittest

from analytics.provider_cost_reconciliation import _require_complete_authenticated_provenance


class ProviderCostProvenanceTests(unittest.TestCase):
    def test_accepts_provenance_for_every_entry_in_every_selected_document(self):
        rows = [
            ("invoice-a.csv", "sha-a", "entry-a", {}),
            ("invoice-b.csv", "sha-b", "entry-b", {}),
        ]
        provenance = [("invoice-a.csv", {}), ("invoice-b.csv", {})]
        _require_complete_authenticated_provenance(rows, provenance, {
            "invoice-a.csv": "sha-a", "invoice-b.csv": "sha-b",
        })

    def test_rejects_signed_document_mixed_with_legacy_document(self):
        rows = [
            ("invoice-a.csv", "sha-a", "entry-a", {}),
            ("invoice-b.csv", "sha-b", "entry-b", {}),
        ]
        with self.assertRaisesRegex(ValueError, "Every selected provider cost entry"):
            _require_complete_authenticated_provenance(
                rows, [("invoice-a.csv", {})],
                {"invoice-a.csv": "sha-a", "invoice-b.csv": "sha-b"},
            )

    def test_rejects_document_with_mixed_authenticated_and_legacy_entries(self):
        rows = [
            ("invoice-a.csv", "sha-a", "entry-a", {}),
            ("invoice-a.csv", "sha-a", "entry-b", {}),
        ]
        with self.assertRaisesRegex(ValueError, "Every selected provider cost entry"):
            _require_complete_authenticated_provenance(
                rows, [("invoice-a.csv", {})], {"invoice-a.csv": "sha-a"},
            )

    def test_rejects_signed_empty_document_without_entry_level_provenance(self):
        rows = [("invoice-a.csv", "sha-a", None, {})]
        with self.assertRaisesRegex(ValueError, "Every selected provider cost entry"):
            _require_complete_authenticated_provenance(
                rows, [], {"invoice-a.csv": "sha-a"},
            )


if __name__ == "__main__":
    unittest.main()
