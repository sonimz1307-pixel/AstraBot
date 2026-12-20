from pathlib import Path
import unittest
import re


ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / "docs" / "NANO_BANANA_3_CHARGE_CANDIDATE.sql"


class Kling3ChargeSqlCandidateTests(unittest.TestCase):
    def test_candidate_has_one_complete_transaction_and_intact_numeric_patterns(self):
        source = SQL.read_text(encoding="utf-8").strip()
        for marker in ("BEGIN;", "COMMIT;", "$function$;"):
            self.assertEqual(source.splitlines().count(marker), 1, marker)
        self.assertTrue(source.endswith("$function$;\nCOMMIT;"))
        patterns = [line.split("!~", 1)[1].strip() for line in source.splitlines() if "!~" in line]
        self.assertEqual(patterns.count("'^[1-9][0-9]*$'"), 5)
        for pattern in patterns:
            self.assertTrue(pattern.endswith("$'"), pattern)

    def test_candidate_accepts_kling_reason_and_validates_runtime_metadata(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("'kling3_kie_create'", source)
        self.assertIn("KLING3_INVALID_METADATA", source)
        self.assertIn("'kling3_turbo_create'", source)
        self.assertIn("KLING3_TURBO_INVALID_METADATA", source)
        self.assertIn("'workspace_topaz_photo'", source)
        self.assertIn("TOPAZ_INVALID_METADATA", source)
        for fragment in (
            "p_meta->>'provider' is distinct from 'kie'",
            "p_meta->>'model' is distinct from 'Kling 3.0 - New'",
            "p_meta->>'origin' is distinct from 'telegram'",
            "not in ('text_to_video', 'image_to_video', 'multi_shot')",
            "not in ('std', 'pro', '4K')",
            "p_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'",
        ):
            self.assertIn(fragment, source)

    def test_kling_idempotency_lookup_checks_exact_reason_user_amount_and_job_contract(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')", source)
        self.assertIn("if p_reason in ('kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo') then", source)
        allowed = re.search(r"if p_reason is null or p_reason not in \(([^)]*)\) then", source)
        self.assertIsNotNone(allowed)
        reasons = re.findall(r"'([^']+)'", allowed.group(1))
        self.assertEqual(len(reasons), len(set(reasons)), "charge reason allowlist must not contain duplicates")
        self.assertIn("v_existing_reason is distinct from p_reason", source)
        self.assertIn("v_existing_user <> p_telegram_user_id", source)
        self.assertIn("v_existing_delta <> -p_amount", source)
        self.assertIn("KLING3_IDEMPOTENCY_SOURCE_CONFLICT", source)
        self.assertIn("if v_existing_count > 1 then", source)
        self.assertIn("v_existing_found := FOUND;", source)
        self.assertIn("if v_existing_found then", source)
        self.assertLess(source.index("v_existing_found := FOUND;"), source.index("select count(*) into v_existing_count"))
        self.assertIn("v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'", source)
        self.assertIn("v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'", source)

    def test_candidate_is_guarded_and_not_an_executable_migration(self):
        source = SQL.read_text(encoding="utf-8")
        self.assertIn("Manual candidate only", source)
        self.assertIn("pg_get_functiondef(rpc)", source)
        self.assertIn("Unexpected charge definition", source)
        self.assertIn("has_function_privilege('anon'", source)
        self.assertIn("has_function_privilege('authenticated'", source)
        self.assertIn("has_function_privilege('service_role'", source)


if __name__ == "__main__":
    unittest.main()
