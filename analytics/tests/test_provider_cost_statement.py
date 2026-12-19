import unittest
from decimal import Decimal

from analytics.provider_cost_import import parse_provider_cost_csv
from analytics.financial_statement import statement_with_provider_entries


HEADER = "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document"
BASE_ROW = "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05T12:00:00Z,invoice-2026-12.csv"


class ProviderCostStatementIntegrationTests(unittest.TestCase):
    def statement(self, entries):
        return statement_with_provider_entries(
            receipts="1000.00",
            cash_refunds="100.00",
            payment_fees="30.00",
            provider_cost_entries=entries,
            operating_expenses="100.00",
            taxes="70.00",
        )

    def test_imported_invoice_with_fx_flows_into_profit_calculation(self):
        csv_text = (
            HEADER + ",rate_to_rub,rate_date,rate_source\n"
            + BASE_ROW + ",90,2026-12-05,provider invoice FX"
        )
        entries = parse_provider_cost_csv(csv_text)
        result = self.statement(entries)
        self.assertEqual(result["provider_costs"], Decimal("112.50"))
        self.assertEqual(result["cash_surplus_after_tax"], Decimal("587.50"))
        self.assertEqual(result["provider_cost_reconciliation"]["converted_count"], 1)
        self.assertEqual(result["provider_cost_reconciliation"]["missing_entry_ids"], [])

    def test_imported_invoice_without_fx_keeps_profit_unknown(self):
        entries = parse_provider_cost_csv(HEADER + "\n" + BASE_ROW)
        result = self.statement(entries)
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(
            result["provider_cost_reconciliation"]["missing_entry_ids"],
            ["kie-001"],
        )

    def test_verified_payment_fee_and_provider_costs_flow_into_statement(self):
        from analytics.financial_statement import statement_with_evidence_entries
        from analytics.payment_fee_import import parse_payment_fee_csv
        fee_csv = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document,"
            "rate_to_rub,rate_date,rate_source\n"
            "fee-1,payment-1,main,0.35,RUB,2026-12-05,fees.csv,1,2026-12-05,fee statement"
        )
        fees = parse_payment_fee_csv(fee_csv)
        costs = parse_provider_cost_csv(
            HEADER + ",rate_to_rub,rate_date,rate_source\n"
            + BASE_ROW + ",90,2026-12-05,provider invoice FX"
        )
        result = statement_with_evidence_entries(
            receipts="1000", cash_refunds="100", payment_fee_entries=fees,
            provider_cost_entries=costs, operating_expenses="100", taxes="70",
        )
        self.assertEqual(result["payment_fees"], Decimal("0.35"))
        self.assertEqual(result["provider_costs"], Decimal("112.50"))
        self.assertEqual(result["cash_surplus_after_tax"], Decimal("617.15"))

    def test_empty_payment_fee_rows_do_not_prove_zero_fees_or_profit(self):
        from analytics.financial_statement import statement_with_evidence_entries
        result = statement_with_evidence_entries(
            receipts="1000", cash_refunds="100", payment_fee_entries=[],
            provider_cost_entries=[
                dict(entry_id="kie-1", amount="1", currency="RUB",
                     rate_to_rub="1", rate_date=__import__("datetime").date(2026, 12, 5),
                     rate_source="invoice", provider="kie", model="Seedance")
            ],
            operating_expenses="100", taxes="70",
        )
        self.assertIsNone(result["payment_fees"])
        self.assertIsNone(result["cash_surplus_after_tax"])

    def test_unverified_payment_fee_keeps_profit_unknown(self):
        from analytics.financial_statement import statement_with_evidence_entries
        from analytics.payment_fee_import import parse_payment_fee_csv
        fee_csv = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document\n"
            "fee-1,payment-1,main,0.35,RUB,2026-12-05,fees.csv"
        )
        fees = parse_payment_fee_csv(fee_csv)
        result = statement_with_evidence_entries(
            receipts="1000", cash_refunds="100", payment_fee_entries=fees,
            provider_cost_entries=[], operating_expenses="100", taxes="70",
        )
        self.assertIsNone(result["payment_fees"])
        self.assertIsNone(result["cash_surplus_after_tax"])
        self.assertEqual(result["payment_fee_reconciliation"]["missing_fee_ids"], ["fee-1"])

    def test_empty_provider_cost_rows_do_not_prove_zero_cost_or_profit(self):
        result = self.statement([])
        self.assertIsNone(result["provider_costs"])
        self.assertIsNone(result["cash_surplus_after_tax"])


if __name__ == "__main__":
    unittest.main()
