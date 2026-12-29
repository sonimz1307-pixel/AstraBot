import unittest
from pathlib import Path


SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_reward_summary.sql").read_text()


class PartnerRewardSummaryCarryTests(unittest.TestCase):
    def test_absent_zero_carry_is_valid_but_missing_fractional_carry_is_review(self):
        self.assertIn(
            "CASE WHEN mod(tenths,10)=0 THEN 0 ELSE -1 END",
            SQL,
        )
        self.assertIn(")<>mod(tenths,10)", SQL)

    def test_summary_still_checks_exact_ledger_and_expected_totals(self):
        self.assertIn("credited<>trunc(tenths/10)", SQL)
        self.assertIn("l.delta_tokens=r.credited", SQL)
        self.assertIn("n<>owner_row.expected_count OR tenths<>owner_row.expected_tenths", SQL)


if __name__ == "__main__":
    unittest.main()
