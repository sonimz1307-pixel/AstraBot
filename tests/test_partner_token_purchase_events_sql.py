import unittest
from pathlib import Path

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_token_purchase_events.sql").read_text()


class PartnerTokenPurchaseEventsSql(unittest.TestCase):
    def test_separate_idempotent_event_table(self):
        self.assertIn("CREATE TABLE partner_rewards_private.token_purchase_events", SQL)
        self.assertIn("UNIQUE (provider,payment_id)", SQL)
        self.assertIn("purchase_type text NOT NULL CHECK (purchase_type = 'topup')", SQL)
        self.assertIn("paid_tokens integer NOT NULL CHECK (paid_tokens > 0)", SQL)

    def test_preparation_uses_authoritative_provider_records(self):
        self.assertIn("FROM public.nabex_tbank_orders", SQL)
        self.assertIn("FROM public.yookassa_payment_intents", SQL)
        self.assertIn("FROM public.partner_referrals", SQL)
        self.assertIn("FROM partner_rewards_private.provider_refund_evidence", SQL)
        self.assertIn("FROM partner_rewards_private.reviewed_accounts", SQL)
        self.assertIn("cash_exclusion_reviews_by_partner", SQL)

    def test_credit_rechecks_provider_referral_and_cash_liability(self):
        credit = SQL[SQL.index("CREATE FUNCTION partner_rewards_private.credit_token_purchase_verified"):]
        self.assertIn("Provider payment/refund evidence is invalid or stale", credit)
        self.assertIn("Referral binding changed after token event preparation", credit)
        self.assertIn("Partner has uncleared cash liability", credit)
        self.assertIn("Cash exclusion review is missing or stale", credit)
        self.assertIn("partner_rewards_private.credit(e.event_id)", credit)

    def test_prepare_credit_and_summary_reject_explicit_refund_detection(self):
        self.assertIn("v_proof.refund_detected IS TRUE OR v_proof.refunded_amount_kop<>0", SQL)
        self.assertIn("proof.refund_detected IS TRUE OR proof.refunded_amount_kop<>0", SQL)

    def test_browser_roles_cannot_call_private_or_public_mutations(self):
        self.assertIn("REVOKE ALL ON FUNCTION partner_rewards_private.prepare_token_purchase(text,text)", SQL)
        self.assertIn("REVOKE ALL ON FUNCTION partner_rewards_private.credit_token_purchase_verified(text,text)", SQL)
        self.assertIn("REVOKE ALL ON FUNCTION public.nabex_prepare_partner_token_purchase(text,text)", SQL)
        self.assertIn("REVOKE ALL ON FUNCTION public.nabex_credit_verified_partner_purchase(text,text)", SQL)
        self.assertIn("GRANT EXECUTE ON FUNCTION public.nabex_credit_verified_partner_purchase(text,text)", SQL)

    def test_summary_requires_fresh_unreversed_provider_evidence(self):
        summary = SQL[SQL.index("CREATE OR REPLACE FUNCTION public.nabex_partner_reward_summary"):]
        self.assertIn("proof.refund_detected IS FALSE", summary)
        self.assertIn("proof.refunded_amount_kop=0", summary)
        self.assertIn("proof.verified_at>=now()-interval '5 minutes'", summary)
        self.assertIn("proof.verified_at<=now()+interval '30 seconds'", summary)

    def test_dashboard_summary_reads_token_purchase_events(self):
        self.assertIn("CREATE OR REPLACE FUNCTION public.nabex_partner_reward_summary", SQL)
        self.assertIn("FROM partner_rewards_private.token_purchase_events e", SQL)
        self.assertIn("a.commission_id=e.event_id", SQL)
        self.assertIn("l.ref_id=e.event_id", SQL)
        self.assertIn("p_channel='telegram'", SQL)
        self.assertIn("p_channel='workspace'", SQL)

    def test_periodic_refund_audit_queue_is_bounded_and_service_role_only(self):
        self.assertIn("CREATE FUNCTION public.nabex_list_partner_token_payments_for_refund_audit", SQL)
        self.assertIn("proof.verified_at < now()-interval '2 minutes'", SQL)
        self.assertIn("LIMIT greatest(1,least(coalesce(p_limit,100),500))", SQL)
        self.assertIn("GRANT EXECUTE ON FUNCTION public.nabex_list_partner_token_payments_for_refund_audit(integer)", SQL)

    def test_does_not_call_legacy_cash_commission_rpc(self):
        self.assertNotIn("partner_apply_topup_commission", SQL)
        self.assertNotIn("INSERT INTO public.partner_commissions", SQL)
        self.assertNotIn("UPDATE public.partner_balances", SQL)
        self.assertNotIn("INSERT INTO public.partner_payouts", SQL)


if __name__ == "__main__":
    unittest.main()
