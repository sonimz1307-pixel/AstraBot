from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "docs" / "KLING3_ATOMIC_REFUND_CANDIDATE.sql"


class Kling3RefundSqlCandidateTests(unittest.TestCase):
    def test_candidate_maps_kling_refund_only_to_kling_source_debit(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("WHEN 'kling3_kie_refund' THEN 'kling3_kie_create'", source)
        self.assertIn("WHEN 'kling3_turbo_refund' THEN 'kling3_turbo_create'", source)
        self.assertIn("WHEN 'workspace_topaz_photo_refund' THEN 'workspace_topaz_photo'", source)
        self.assertIn("'workspace_topaz_photo'", source)
        self.assertIn("'kling3_turbo_create'", source)
        self.assertIn("'kling3_kie_create'", source)
        self.assertIn("'kling3_kie_refund'", source)
        self.assertIn("'kling3_turbo_refund'", source)
        self.assertIn("'workspace_topaz_photo_refund'", source)

    def test_candidate_checks_exact_source_user_reason_and_amount(self):
        source = SQL.read_text(encoding="utf-8")
        for fragment in (
            "v_source.telegram_user_id IS DISTINCT FROM p_telegram_user_id",
            "v_source.reason IS DISTINCT FROM v_charge_reason",
            "v_source.delta_tokens IS DISTINCT FROM -p_amount",
            "IF v_count <> 1 THEN",
            "REFUND_SOURCE_MISSING",
        ):
            self.assertIn(fragment, source)

    def test_candidate_serializes_retries_and_rejects_conflicting_credits(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("pg_advisory_xact_lock", source)
        self.assertIn("REFUND_EXISTING_CREDIT_CONFLICT", source)
        self.assertIn("REFUND_CREDIT_METADATA_CONFLICT", source)
        self.assertIn("REFUND_CANDIDATE_BASELINE_MISMATCH", source)

    def test_candidate_preserves_restricted_execution_privileges(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("has_function_privilege('anon'", source)
        self.assertIn("has_function_privilege('authenticated'", source)
        self.assertIn("has_function_privilege('service_role'", source)


if __name__ == "__main__":
    unittest.main()
