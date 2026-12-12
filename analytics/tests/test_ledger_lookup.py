import unittest
from unittest.mock import MagicMock

from analytics.ledger_lookup import fetch_persisted_ledger_evidence


class ReadOnlyLedgerLookupTests(unittest.TestCase):
    def setUp(self):
        self.row = (
            "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "seedance25_video",
            -12,
            {"ref_tag": "charge-123"},
            "2026-01-03T10:00:00Z",
        )
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = [self.row]

    def test_fetches_minimal_row_and_resolves_original_tag(self):
        result = fetch_persisted_ledger_evidence(
            self.connection, "charge-123", "seedance25_video"
        )
        self.assertEqual(result["ref_id"], self.row[0])
        self.assertEqual(result["delta_tokens"], -12)
        self.assertEqual(result["reason"], "seedance25_video")
        self.assertEqual(result["created_at"], self.row[4])
        statements = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(statements[0], "SET TRANSACTION READ ONLY")
        self.assertIn("SET LOCAL statement_timeout", statements[1])
        self.assertIn("SELECT ref_id, reason, delta_tokens, meta, created_at", statements[2])
        self.assertIn("meta->>'ref_tag' = %s", statements[2])
        self.assertNotIn("SELECT *", statements[2])
        self.assertEqual(
            self.cursor.execute.call_args_list[2].args[1],
            ("charge-123", "charge-123"),
        )

    def test_accepts_exact_persisted_uuid(self):
        result = fetch_persisted_ledger_evidence(
            self.connection, self.row[0], "seedance25_video"
        )
        self.assertEqual(result["ref_id"], self.row[0])

    def test_optional_owner_check_uses_a_narrow_projection(self):
        self.cursor.fetchall.return_value = [(*self.row, 42)]
        result = fetch_persisted_ledger_evidence(
            self.connection, "charge-123", "seedance25_video",
            expected_user_id=42,
        )
        self.assertEqual(result["telegram_user_id"], 42)
        sql = self.cursor.execute.call_args_list[2].args[0]
        self.assertIn("created_at, telegram_user_id", sql)
        with self.assertRaisesRegex(ValueError, "owner does not match"):
            fetch_persisted_ledger_evidence(
                self.connection, "charge-123", "seedance25_video",
                expected_user_id=43,
            )

    def test_rejects_invalid_expected_user_id_before_query(self):
        for value in (0, -1, True, "42"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fetch_persisted_ledger_evidence(
                    self.connection, "charge-123", "seedance25_video",
                    expected_user_id=value,
                )
        self.connection.cursor.assert_not_called()

    def test_rejects_missing_or_ambiguous_reference(self):
        for rows in ([], [self.row, self.row]):
            with self.subTest(rows=len(rows)):
                self.cursor.fetchall.return_value = rows
                with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                    fetch_persisted_ledger_evidence(
                        self.connection, "charge-123", "seedance25_video"
                    )

    def test_rejects_reason_mismatch(self):
        self.cursor.fetchall.return_value = [(
            self.row[0], "other_reason", -12, self.row[3], self.row[4]
        )]
        with self.assertRaisesRegex(ValueError, "reason does not match"):
            fetch_persisted_ledger_evidence(
                self.connection, "charge-123", "seedance25_video"
            )

    def test_rejects_credit_or_zero_delta(self):
        for delta in (0, 12):
            with self.subTest(delta=delta):
                self.cursor.fetchall.return_value = [(
                    self.row[0], self.row[1], delta, self.row[3], self.row[4]
                )]
                with self.assertRaisesRegex(ValueError, "not a token debit"):
                    fetch_persisted_ledger_evidence(
                        self.connection, "charge-123", "seedance25_video"
                    )

    def test_rejects_invalid_metadata(self):
        self.cursor.fetchall.return_value = [(
            self.row[0], self.row[1], -12, "not-json-object", self.row[4]
        )]
        with self.assertRaisesRegex(ValueError, "metadata is invalid"):
            fetch_persisted_ledger_evidence(
                self.connection, "charge-123", "seedance25_video"
            )

    def test_rejects_missing_connection_or_inputs(self):
        with self.assertRaisesRegex(ValueError, "connection"):
            fetch_persisted_ledger_evidence(
                None, "charge-123", "seedance25_video"
            )
        for source_ref, reason in (("", "seedance25_video"), ("charge-123", " ")):
            with self.subTest(source_ref=source_ref, reason=reason):
                with self.assertRaises(ValueError):
                    fetch_persisted_ledger_evidence(
                        self.connection, source_ref, reason
                    )


if __name__ == "__main__":
    unittest.main()
