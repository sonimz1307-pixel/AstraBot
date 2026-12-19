import unittest
from unittest.mock import Mock

from analytics.financial_import_pipeline import (
    import_payment_fee_csv_to_staging,
    import_provider_cost_csv_to_staging,
)


class FinancialImportPipelineTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)

    def test_provider_cost_csv_is_parsed_then_persisted(self):
        csv_text = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance 2.5,task-1,1.25,USD,2026-12-01,provider.csv"
        )
        result = import_provider_cost_csv_to_staging(
            self.conn, content=csv_text, source_document="provider.csv"
        )
        self.assertEqual(result["source_kind"], "provider_cost")
        self.assertEqual(result["inserted_count"], 1)
        params = self.conn.execute.call_args.args[1]
        self.assertEqual(params[0:2], ("provider_cost", "provider.csv"))
        self.assertEqual(params[3], "cost-1")

    def test_payment_fee_csv_is_parsed_then_persisted(self):
        csv_text = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document\n"
            "fee-1,payment-1,main,0.35,RUB,2026-12-01,fees.csv"
        )
        result = import_payment_fee_csv_to_staging(
            self.conn, content=csv_text, source_document="fees.csv"
        )
        self.assertEqual(result["source_kind"], "payment_fee")
        self.assertEqual(result["inserted_count"], 1)
        params = self.conn.execute.call_args.args[1]
        self.assertEqual(params[0:2], ("payment_fee", "fees.csv"))
        self.assertEqual(params[3], "fee-1")

    def test_document_mismatch_is_rejected_before_database_write(self):
        csv_text = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance,task-1,1.25,USD,2026-12-01,other.csv"
        )
        with self.assertRaisesRegex(ValueError, "must match"):
            import_provider_cost_csv_to_staging(
                self.conn, content=csv_text, source_document="provider.csv"
            )
        self.conn.execute.assert_not_called()

    def test_empty_csv_document_is_not_persisted_as_an_empty_import(self):
        csv_text = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
        )
        with self.assertRaisesRegex(ValueError, "no entries"):
            import_provider_cost_csv_to_staging(
                self.conn, content=csv_text, source_document="empty.csv"
            )
        self.conn.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
