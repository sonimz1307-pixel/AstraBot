import re
import unittest
from pathlib import Path


SQL = (Path(__file__).resolve().parents[1]
       / "scripts/partner_token_manual_review_candidate.sql").read_text(encoding="utf-8")
CLEAN = re.sub(r"--[^\n]*", "", SQL)


class ManualReviewCandidateContract(unittest.TestCase):
    def test_requires_receipt_and_refund_evidence(self):
        self.assertIn("JOIN partner_rewards_private.receipts r", CLEAN)
        self.assertIn("p.refund_detected IS TRUE OR p.refunded_amount_kop > 0", CLEAN)
        self.assertIn("Recorded reward and refund evidence required", CLEAN)

    def test_retries_require_same_decision(self):
        self.assertIn("ON CONFLICT (request_id) DO NOTHING", CLEAN)
        for field in ("event_id", "reviewer_id", "decision", "evidence_reference"):
            self.assertIn("prior." + field + " IS DISTINCT FROM", CLEAN)

    def test_only_trusted_backend_can_record(self):
        self.assertIn("FROM PUBLIC, anon, authenticated", CLEAN)
        self.assertIn("TO service_role", CLEAN)
        self.assertIn("SECURITY DEFINER SET search_path = pg_catalog", CLEAN)

    def test_no_financial_mutation_or_refund_clearance(self):
        self.assertEqual(len(re.findall(r"\bINSERT\s+INTO\b", CLEAN, re.I)), 1)
        self.assertIn("INSERT INTO partner_rewards_private.refund_review_decisions", CLEAN)
        self.assertNotRegex(CLEAN, r"(?i)\b(UPDATE|DELETE|TRUNCATE)\b")
        self.assertNotIn("credit_verified", CLEAN)
        self.assertNotIn("bot_balance_ledger", CLEAN)
