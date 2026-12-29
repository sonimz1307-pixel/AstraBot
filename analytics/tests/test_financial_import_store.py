import json
import unittest
from unittest.mock import Mock

from analytics.financial_import_store import (
    FinancialImportConflictError,
    persist_financial_import,
)


class FinancialImportStoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)
        self.raw = "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\nrow-1,kie,Seedance,task-1,1.25,USD,2026-12-01,invoice.csv"
        self.entries = [{
            "entry_id": "row-1", "provider": "kie", "model": "Seedance",
            "generation_ref": "task-1", "amount": "1.25", "currency": "USD",
            "incurred_at": "2026-12-01", "source_document": "invoice.csv",
        }]

    def call_store(self, **overrides):
        args = {
            "source_kind": "provider_cost",
            "source_document": "invoice.csv",
            "raw_content": self.raw,
            "entries": self.entries,
        }
        args.update(overrides)
        return persist_financial_import(self.conn, **args)

    def test_persists_through_guarded_database_function(self):
        result = self.call_store()
        self.assertEqual(result["inserted_count"], 1)
        self.assertEqual(result["replayed_count"], 0)
        self.assertEqual(result["entry_count"], 1)
        sql, params = self.conn.execute.call_args.args
        self.assertIn("persist_financial_import_entry", sql)
        self.assertEqual(params[0:2], ("provider_cost", "invoice.csv"))
        self.assertEqual(len(params[2]), 64)
        self.assertEqual(params[3], "row-1")
        self.assertEqual(json.loads(params[4])["entry_id"], "row-1")

    def test_identical_replay_is_reported_without_duplicate_insert(self):
        self.conn.execute.return_value.fetchone.return_value = (False,)
        result = self.call_store()
        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["replayed_count"], 1)

    def test_identical_bytes_have_same_digest_even_under_another_document_name(self):
        first = self.call_store()
        self.conn.reset_mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)
        second = self.call_store(
            source_document="renamed-invoice.csv",
            entries=[{**self.entries[0], "source_document": "renamed-invoice.csv"}],
        )
        self.assertEqual(first["content_sha256"], second["content_sha256"])
        self.assertNotEqual(first["source_document"], second["source_document"])

    def test_changed_document_or_entry_is_a_conflict(self):
        self.conn.execute.side_effect = RuntimeError(
            'duplicate key value violates unique constraint "financial_import_documents_source_kind_content_sha256_key"'
        )
        with self.assertRaises(FinancialImportConflictError):
            self.call_store()

    def test_duplicate_entry_ids_are_rejected_before_write(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.call_store(entries=self.entries * 2)
        self.conn.execute.assert_not_called()

    def test_document_reference_must_match(self):
        changed = [{**self.entries[0], "source_document": "other.csv"}]
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.call_store(entries=changed)
        self.conn.execute.assert_not_called()

    def test_rejects_unknown_source_kind_and_missing_connection(self):
        with self.assertRaisesRegex(ValueError, "source_kind"):
            self.call_store(source_kind="unknown")
        with self.assertRaisesRegex(ValueError, "connection"):
            persist_financial_import(
                object(), source_kind="provider_cost",
                source_document="invoice.csv", raw_content=self.raw,
                entries=self.entries,
            )
        self.conn.execute.assert_not_called()

    def test_payment_fee_uses_fee_id(self):
        fee = [{
            "fee_id": "fee-1", "payment_id": "payment-1",
            "shop_account": "main", "amount": "0.35", "currency": "RUB",
            "charged_at": "2026-12-01", "source_document": "fees.csv",
        }]
        result = self.call_store(
            source_kind="payment_fee", source_document="fees.csv",
            raw_content="fee_id,payment_id\nfee-1,payment-1", entries=fee,
        )
        self.assertEqual(result["inserted_count"], 1)
        self.assertEqual(self.conn.execute.call_args.args[1][3], "fee-1")


if __name__ == "__main__":
    unittest.main()
