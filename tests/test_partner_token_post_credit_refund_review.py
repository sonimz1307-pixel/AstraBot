import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SQL = (ROOT / "scripts/partner_token_refund_review.sql").read_text(encoding="utf-8")


def without_sql_comments(source: str) -> str:
    return re.sub(r"--[^\n]*", "", source)


class PartnerTokenPostCreditRefundReviewContract(unittest.TestCase):
    def test_refunded_rewards_require_manual_review_without_automatic_adjustment(self):
        self.assertIn("'manual_review'::text AS review_action", SQL)
        self.assertIn("false AS automatic_adjustment_allowed", SQL)
        self.assertIn("WHERE p.refund_detected OR p.refunded_amount_kop > 0", SQL)

    def test_review_runs_in_repeatable_read_only_transaction(self):
        clean = without_sql_comments(SQL).lstrip().lower()
        self.assertTrue(clean.startswith("begin isolation level repeatable read read only;"))
        self.assertTrue(clean.rstrip().endswith("rollback;"))

    def test_review_uses_event_and_ledger_evidence_not_guessed_debt(self):
        for field in (
            "e.event_id", "e.partner_id", "e.paid_tokens",
            "r.credited AS credited_tokens", "p.refund_detected",
            "p.refunded_amount_kop", "l.ref_id = e.event_id",
            "l.delta_tokens = r.credited", "carry_only",
            "amount_unknown",
        ):
            self.assertIn(field, SQL)

    def test_missing_receipt_and_missing_evidence_are_separate_coverage_cases(self):
        self.assertIn("r.commission_id IS NULL AS missing_receipt", SQL)
        self.assertIn("p.payment_id IS NULL AS missing_evidence", SQL)
        self.assertIn("has_refund_observation", SQL)

    def test_review_script_never_mutates_or_creates_financial_records(self):
        clean = without_sql_comments(SQL)
        forbidden = re.compile(
            r"\b(?:INSERT\s+INTO|UPDATE\s+[\w.]+\s+SET|DELETE\s+FROM|"
            r"TRUNCATE|CREATE\s+(?:TABLE|FUNCTION|INDEX)|ALTER\s+TABLE|"
            r"DROP\s+(?:TABLE|FUNCTION))\b",
            re.IGNORECASE,
        )
        self.assertIsNone(forbidden.search(clean))
        self.assertNotIn("nabex_credit_verified_partner_purchase", clean)
        self.assertNotIn("partner_rewards_private.credit(", clean)

    def test_report_explicitly_warns_not_to_treat_credits_as_debt(self):
        self.assertIn("Never infer a debt", SQL)
        self.assertIn("These are not eligible credits", SQL)


if __name__ == "__main__":
    unittest.main()
