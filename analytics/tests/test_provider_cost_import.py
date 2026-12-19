import unittest
from datetime import date
from decimal import Decimal

from analytics.provider_cost_import import parse_provider_cost_csv


HEADER = "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document"
BASE = HEADER + "\nkie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05T12:00:00Z,invoice-2026-12.csv"


class ProviderCostImportTests(unittest.TestCase):
    def test_imports_auditable_row_without_inventing_fx(self):
        rows = parse_provider_cost_csv(BASE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "kie")
        self.assertEqual(rows[0]["model"], "Seedance 2.5")
        self.assertEqual(rows[0]["generation_ref"], "task-123")
        self.assertEqual(rows[0]["amount"], Decimal("1.25"))
        self.assertEqual(rows[0]["fx_status"], "pending")
        self.assertIsNone(rows[0]["amount_rub"])

    def test_date_only_incured_at_remains_calendar_date(self):
        from datetime import date
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance 2.5,task-1,2,USD,2026-09-01,invoice.csv\n"
        )
        result = parse_provider_cost_csv(content)
        self.assertIs(type(result[0]["incurred_at"]), date)
        self.assertEqual(result[0]["incurred_at"], date(2026, 9, 1))

    def test_timestamp_incured_at_requires_timezone(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance 2.5,task-1,2,USD,2026-09-01T12:00:00,invoice.csv\n"
        )
        with self.assertRaisesRegex(ValueError, "timestamps require a timezone"):
            parse_provider_cost_csv(content)

    def test_converts_only_with_complete_fx_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05T12:00:00Z,invoice-2026-12.csv,90,2026-12-05,invoice FX"
        row = parse_provider_cost_csv(csv_text)[0]
        self.assertEqual(row["fx_status"], "converted")
        self.assertEqual(row["amount_rub"], Decimal("112.50"))
        self.assertEqual(row["rate_date"], date(2026, 12, 5))

    def test_rejects_partial_fx_evidence(self):
        csv_text = HEADER + ",rate_to_rub,rate_date,rate_source\n" + "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,invoice.csv,90,,"
        with self.assertRaisesRegex(ValueError, "Incomplete FX evidence"):
            parse_provider_cost_csv(csv_text)

    def test_rejects_duplicate_invoice_line_ids(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            parse_provider_cost_csv(BASE + "\n" + BASE.split("\n", 1)[1])

    def test_rejects_noncanonical_provider_cost_identifiers(self):
        for row in (
            " kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5, task-123,1.25,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,invoice.csv ",
        ):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "canonical identifier"):
                parse_provider_cost_csv(HEADER + "\n" + row)

    def test_rejects_missing_document_or_generation_reference(self):
        for row in (
            "kie-001,kie,Seedance 2.5,task-123,1.25,USD,2026-12-05,",
            "kie-001,kie,Seedance 2.5,,1.25,USD,2026-12-05,invoice.csv",
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_provider_cost_csv(HEADER + "\n" + row)

    def test_rejects_invalid_amount_currency_and_date(self):
        for changes in (
            "kie-001,kie,Seedance 2.5,task-123,-1,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,NaN,USD,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,1,US,2026-12-05,invoice.csv",
            "kie-001,kie,Seedance 2.5,task-123,1,USD,not-a-date,invoice.csv",
        ):
            with self.subTest(row=changes), self.assertRaises(ValueError):
                parse_provider_cost_csv(HEADER + "\n" + changes)

    def test_rejects_missing_columns_and_duplicate_headers(self):
        with self.assertRaises(ValueError):
            parse_provider_cost_csv("entry_id,provider\n1,kie")
        with self.assertRaisesRegex(ValueError, "Duplicate CSV column"):
            parse_provider_cost_csv(HEADER + ",amount\n" + BASE.split("\n", 1)[1] + ",1")


    def test_rejects_unrecognized_provider_cost_columns(self):
        csv_text = HEADER + ",unreviewed_total\n" + BASE.split("\n", 1)[1] + ",999"
        with self.assertRaisesRegex(ValueError, "Unexpected provider cost CSV columns: unreviewed_total"):
            parse_provider_cost_csv(csv_text)

    def test_rejects_rows_with_extra_columns(self):
        with self.assertRaisesRegex(ValueError, "Too many CSV fields"):
            parse_provider_cost_csv(BASE + ",unexpected")


class ProviderCostReconciliationTests(unittest.TestCase):
    def test_staged_invoice_rejects_partial_fx_evidence(self):
        from analytics.provider_cost_reconciliation import _invoice_rows
        payload = {
            "entry_id": "entry-1",
            "source_document": "invoice-1",
            "provider": "kie",
            "generation_ref": "task-1",
            "amount": "1.25",
            "currency": "USD",
            "rate_to_rub": "90",
            "rate_date": None,
            "rate_source": None,
        }
        with self.assertRaisesRegex(ValueError, "incomplete FX evidence"):
            _invoice_rows([("invoice-1", "entry-1", payload)], "kie")

    def test_imported_provider_reconciliation_rejects_empty_document_scope(self):
        from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
        with self.assertRaisesRegex(ValueError, "source document"):
            reconcile_imported_provider_costs(
                None, None, provider="kie", source_documents=[],
                expected_entry_ids=["invoice-entry-1"],
            )

    def test_imported_provider_reconciliation_rejects_empty_verified_entry_scope(self):
        from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
        with self.assertRaisesRegex(ValueError, "entry ID"):
            reconcile_imported_provider_costs(
                None, None, provider="kie", source_documents=["invoice.csv"],
                expected_entry_ids=[],
            )


    def test_imported_provider_reconciliation_requires_complete_coverage_arguments(self):
        from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
        with self.assertRaisesRegex(ValueError, "both reporting period boundaries"):
            reconcile_imported_provider_costs(
                None, None, provider="kie", source_documents=["invoice.csv"],
                coverage_manifest=[{"source_document": "invoice.csv"}],
            )
        with self.assertRaisesRegex(ValueError, "both reporting period boundaries"):
            reconcile_imported_provider_costs(
                None, None, provider="kie", source_documents=["invoice.csv"],
                period_start="2026-12-01",
            )

    def setUp(self):
        from analytics.provider_cost_import import reconcile_provider_costs
        self.reconcile = reconcile_provider_costs
        self.costs = [{
            "entry_id": "invoice-1", "provider": "kie", "model": "Seedance 2.5",
            "generation_ref": "task-1", "amount_rub": Decimal("90.00"),
        }]
        self.generations = [{
            "generation_ref": "task-1", "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "charge_ref": "charge-1",
            "charge_reason": "seedance25_video",
        }]
        self.charges = [{
            "ref_id": "charge-1", "reason": "seedance25_video", "delta_tokens": -20,
        }]

    def test_matches_invoice_to_successful_generation_and_token_debit(self):
        result = self.reconcile(self.costs, self.generations, self.charges)
        self.assertTrue(result["is_reconciled"])
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["total_rub"], Decimal("90.00"))
        self.assertEqual(result["by_model"][0]["model"], "Seedance 2.5")

    def test_missing_source_is_not_treated_as_empty(self):
        result = self.reconcile(self.costs, None, self.charges)
        self.assertFalse(result["is_reconciled"])
        self.assertIn("generation_entries", result["missing_sources"])
        self.assertIsNone(result["total_rub"])

    def test_unknown_generation_is_not_matched(self):
        result = self.reconcile(self.costs, [], self.charges)
        self.assertEqual(result["issues"][0]["reason"], "generation_not_found")
        self.assertIsNone(result["total_rub"])

    def test_failed_generation_is_not_counted_as_completed_cost(self):
        jobs = [{**self.generations[0], "status": "FAILED"}]
        result = self.reconcile(self.costs, jobs, self.charges)
        self.assertEqual(result["issues"][0]["reason"], "generation_not_successful")
        self.assertIsNone(result["total_rub"])

    def test_provider_and_model_must_match(self):
        jobs = [{**self.generations[0], "provider": "suno"}]
        result = self.reconcile(self.costs, jobs, self.charges)
        self.assertEqual(result["issues"][0]["reason"], "provider_mismatch")
        jobs = [{**self.generations[0], "model": "Kling"}]
        result = self.reconcile(self.costs, jobs, self.charges)
        self.assertEqual(result["issues"][0]["reason"], "model_mismatch")

    def test_cost_requires_a_matching_negative_token_debit(self):
        result = self.reconcile(self.costs, self.generations, [])
        self.assertEqual(result["issues"][0]["reason"], "charge_not_found")
        credits = [{**self.charges[0], "delta_tokens": 20}]
        result = self.reconcile(self.costs, self.generations, credits)
        self.assertEqual(result["issues"][0]["reason"], "charge_is_not_a_debit")

    def test_charge_reason_must_match_generation_billing_reason(self):
        wrong_reason = [{**self.charges[0], "reason": "seedance25_video_refund"}]
        result = self.reconcile(self.costs, self.generations, wrong_reason)
        self.assertEqual(result["issues"][0]["reason"], "charge_reason_mismatch")
        self.assertIsNone(result["total_rub"])

    def test_generation_requires_expected_charge_reason(self):
        jobs = [{key: value for key, value in self.generations[0].items()
                 if key != "charge_reason"}]
        with self.assertRaisesRegex(ValueError, "charge_reason"):
            self.reconcile(self.costs, jobs, self.charges)

    def test_missing_fx_keeps_total_unknown(self):
        costs = [{key: value for key, value in self.costs[0].items() if key != "amount_rub"}]
        result = self.reconcile(costs, self.generations, self.charges)
        self.assertEqual(result["matched_count"], 1)
        self.assertIsNone(result["total_rub"])
        self.assertFalse(result["is_reconciled"])

    def test_reconciliation_rejects_noncanonical_source_and_join_ids(self):
        cases = [
            ( [{**self.costs[0], "entry_id": " invoice-1 "}], self.generations, self.charges ),
            ( [{**self.costs[0], "generation_ref": " task-1 "}], self.generations, self.charges ),
            ( self.costs, [{**self.generations[0], "generation_ref": " task-1 "}], self.charges ),
            ( self.costs, [{**self.generations[0], "charge_ref": " charge-1 "}], self.charges ),
            ( self.costs, self.generations, [{**self.charges[0], "ref_id": " charge-1 "}] ),
        ]
        for costs, generations, charges in cases:
            with self.subTest(costs=costs, generations=generations, charges=charges):
                with self.assertRaisesRegex(ValueError, "canonical"):
                    self.reconcile(costs, generations, charges)

    def test_rejects_boolean_and_fractional_charge_deltas(self):
        for delta in (True, "1.5"):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, "integer delta_tokens"):
                self.reconcile(self.costs, self.generations, [
                    {"ref_id": "charge-1", "reason": "generation", "delta_tokens": delta}
                ])

    def test_rejects_invalid_converted_rub_amount(self):
        costs = [{**self.costs[0], "amount_rub": "NaN"}]
        with self.assertRaisesRegex(ValueError, "finite and nonnegative"):
            self.reconcile(costs, self.generations, self.charges)


    def test_one_token_charge_cannot_be_reused_for_multiple_provider_generations(self):
        generations = self.generations + [{
            "generation_ref": "task-2", "provider": "kie", "model": "Seedance 2.5",
            "status": "success", "charge_ref": "charge-1",
            "charge_reason": "seedance25_video",
        }]
        costs = self.costs + [{
            "entry_id": "invoice-2", "provider": "kie", "model": "Seedance 2.5",
            "generation_ref": "task-2", "amount_rub": Decimal("90.00"),
        }]
        with self.assertRaisesRegex(ValueError, "assigned to multiple provider generations"):
            self.reconcile(costs, generations, self.charges)

    def test_duplicate_source_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.reconcile(self.costs * 2, self.generations, self.charges)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.reconcile(self.costs, self.generations * 2, self.charges)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.reconcile(self.costs, self.generations, self.charges * 2)


    def test_multiple_invoice_lines_for_one_generation_are_ambiguous_and_block_totals(self):
        costs = self.costs + [{
            "entry_id": "invoice-duplicate-line", "provider": "kie",
            "model": "Seedance 2.5", "generation_ref": "task-1",
            "amount_rub": Decimal("90.00"),
        }]
        result = self.reconcile(costs, self.generations, self.charges)
        self.assertFalse(result["is_reconciled"])
        self.assertEqual(result["matched_count"], 2)
        self.assertEqual(result["matched_entry_ids"], ["invoice-1", "invoice-duplicate-line"])
        self.assertEqual(result["unmatched_entry_ids"], [])
        self.assertEqual(result["ambiguous_generation_refs"], ["task-1"])
        self.assertEqual(result["by_model"][0]["ambiguous_count"], 2)
        self.assertIsNone(result["by_model"][0]["total_rub"])
        self.assertEqual(
            {issue["reason"] for issue in result["issues"]},
            {"multiple_invoice_lines_for_generation"},
        )
        self.assertIsNone(result["total_rub"])

    def test_partial_fx_evidence_never_produces_a_partial_model_total(self):
        costs = [
            self.costs[0],
            {
                "entry_id": "invoice-2", "provider": "kie", "model": "Seedance 2.5",
                "generation_ref": "task-2", "amount_rub": None,
            },
        ]
        jobs = self.generations + [{
            "generation_ref": "task-2", "provider": "kie", "model": "Seedance 2.5",
            "status": "completed", "charge_ref": "charge-2",
            "charge_reason": "seedance25_video",
        }]
        charges = self.charges + [{
            "ref_id": "charge-2", "reason": "seedance25_video", "delta_tokens": -20,
        }]
        result = self.reconcile(costs, jobs, charges)
        self.assertEqual(result["matched_count"], 2)
        self.assertFalse(result["is_reconciled"])
        self.assertIsNone(result["total_rub"])
        self.assertEqual(result["by_model"][0]["unknown_fx_count"], 1)
        self.assertIsNone(result["by_model"][0]["total_rub"])

    def test_unmatched_generation_prevents_total_from_appearing_complete(self):
        costs = self.costs + [{
            "entry_id": "invoice-2", "provider": "kie", "model": "Seedance 2.5",
            "generation_ref": "missing-task", "amount_rub": Decimal("10.00"),
        }]
        result = self.reconcile(costs, self.generations, self.charges)
        self.assertFalse(result["is_reconciled"])
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["unmatched_entry_ids"], ["invoice-2"])
        self.assertIsNone(result["total_rub"])


if __name__ == "__main__":
    unittest.main()
