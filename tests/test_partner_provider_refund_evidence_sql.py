import unittest
from pathlib import Path

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_verified_purchase.sql").read_text()


class ProviderRefundEvidenceSql(unittest.TestCase):
    def test_evidence_is_provider_scoped_and_unique(self):
        self.assertIn("CREATE TABLE partner_rewards_private.provider_refund_evidence", SQL)
        self.assertIn("PRIMARY KEY (provider,payment_id)", SQL)
        self.assertIn("CHECK (currency = 'RUB')", SQL)
        self.assertIn("CHECK (refunded_amount_kop <= gross_amount_kop)", SQL)
        self.assertIn("REVOKE ALL ON partner_rewards_private.provider_refund_evidence FROM PUBLIC", SQL)

    def test_provider_native_payment_ids_are_not_forced_to_uuid(self):
        candidate = (Path(__file__).resolve().parents[1] / "scripts/partner_credit_candidate.sql").read_text()
        self.assertIn("payment_id text NOT NULL", candidate)
        self.assertIn("payment_id text NOT NULL", SQL)
        self.assertIn("order_id uuid", SQL)
        self.assertIn("o.id = e.order_id AND o.bank_payment_id = e.payment_id", SQL)
        self.assertIn("ELSE e.payment_id END", SQL)

    def test_token_summary_uses_tbank_order_id_not_bank_payment_id(self):
        summary = (Path(__file__).resolve().parents[1] / "scripts/partner_reward_summary.sql").read_text()
        self.assertIn("tb-' || s.order_id::text ELSE s.payment_id END", summary)

    def test_credit_requires_fresh_full_payment_proof(self):
        self.assertIn("FROM partner_rewards_private.provider_refund_evidence", SQL)
        self.assertIn("FOR SHARE", SQL)
        self.assertIn("THEN 'CONFIRMED' ELSE 'succeeded' END", SQL)
        self.assertIn("proof.gross_amount_kop <> e.amount_kop", SQL)
        self.assertIn("proof.refund_detected IS TRUE", SQL)
        self.assertIn("proof.refunded_amount_kop <> 0", SQL)
        self.assertIn("proof.verified_at < now() - interval '5 minutes'", SQL)
        self.assertIn("proof.verified_at > now() + interval '30 seconds'", SQL)

    def test_refund_detection_flag_is_independent_of_exact_refund_amount(self):
        self.assertIn("refund_detected boolean NOT NULL DEFAULT false", SQL)
        self.assertIn("p_refund_detected boolean DEFAULT NULL", SQL)
        self.assertIn("refund_detected = current_evidence.refund_detected OR EXCLUDED.refund_detected", SQL)
        self.assertIn("proof.refund_detected IS TRUE", SQL)

    def test_refund_evidence_is_monotonic_and_amount_mismatch_fails_closed(self):
        self.assertIn("GREATEST(current_evidence.refunded_amount_kop", SQL)
        self.assertIn("current_evidence.refund_detected AND NOT EXCLUDED.refund_detected", SQL)
        self.assertIn("refunded_amount_kop = GREATEST(current_evidence.refunded_amount_kop", SQL)
        self.assertIn("Provider evidence amount/currency conflicts with existing payment", SQL)

    def test_idempotent_replay_rechecks_refund_evidence_before_return(self):
        evidence = SQL.index("Provider payment/refund evidence is invalid or stale")
        replay = SQL.index("IF prior.commission_id IS NOT NULL")
        return_prior = SQL.index("RETURN prior")
        self.assertLess(evidence, replay)
        self.assertLess(replay, return_prior)

    def test_refund_evidence_is_checked_before_ledger_credit(self):
        evidence = SQL.index("Provider payment/refund evidence is invalid or stale")
        ledger = SQL.index("RETURN partner_rewards_private.credit(cid)")
        self.assertLess(evidence, ledger)


if __name__ == "__main__":
    unittest.main()
