import unittest

from analytics.ledger_reference import resolve_persisted_ledger_reference


class PersistedLedgerReferenceTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": "seedance-charge-123"},
        }

    def test_matches_persisted_uuid(self):
        self.assertEqual(
            resolve_persisted_ledger_reference(self.row["ref_id"], self.row),
            self.row["ref_id"],
        )

    def test_resolves_original_tag_to_persisted_uuid(self):
        self.assertEqual(
            resolve_persisted_ledger_reference("seedance-charge-123", self.row),
            self.row["ref_id"],
        )

    def test_rejects_unrelated_reference(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            resolve_persisted_ledger_reference("other-charge", self.row)

    def test_rejects_tag_when_meta_is_missing(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            resolve_persisted_ledger_reference(
                "seedance-charge-123", {"ref_id": self.row["ref_id"]}
            )

    def test_rejects_missing_or_invalid_evidence(self):
        for source_ref, row in (
            (" ", self.row),
            ("seedance-charge-123", None),
            ("seedance-charge-123", {"meta": {"ref_tag": "seedance-charge-123"}}),
        ):
            with self.subTest(source_ref=source_ref, row=row):
                with self.assertRaises(ValueError):
                    resolve_persisted_ledger_reference(source_ref, row)


if __name__ == "__main__":
    unittest.main()
