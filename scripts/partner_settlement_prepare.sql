-- Candidate only. Apply after partner_reward_summary.sql and only in disposable PG tests first.
-- This is a preparation gate, not a payment webhook handler and not a credit operation.
-- Cash exclusion is an explicit, independently reviewed attestation because the
-- legacy payout schema has no per-commission allocation key.
BEGIN;

CREATE TABLE partner_rewards_private.cash_exclusion_reviews (
    commission_id uuid PRIMARY KEY,
    partner_id bigint NOT NULL CHECK (partner_id > 0),
    reviewed_by bigint NOT NULL CHECK (reviewed_by > 0),
    review_reference text NOT NULL CHECK (btrim(review_reference) <> ''),
    reviewed_at timestamptz NOT NULL
);
REVOKE ALL ON partner_rewards_private.cash_exclusion_reviews FROM PUBLIC, anon, authenticated, service_role;

CREATE FUNCTION partner_rewards_private.prepare_settlement(p_commission_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, partner_rewards_private, public
AS $$
DECLARE
    c public.partner_commissions;
    m partner_rewards_private.reviewed_accounts;
    cash_review partner_rewards_private.cash_exclusion_reviews;
    proof partner_rewards_private.provider_refund_evidence;
    v_provider text;
    v_payment_id text;
    v_order_id uuid;
    v_amount_kop bigint;
    v_tokens integer;
    v_buyer bigint;
    v_ref_count bigint;
    v_ref_partner bigint;
    v_balance record;
    existing partner_rewards_private.settlement;
BEGIN
    IF p_commission_id IS NULL THEN
        RETURN jsonb_build_object('status','review_required','reason','missing_commission_id');
    END IF;

    SELECT * INTO c FROM public.partner_commissions
      WHERE id = p_commission_id FOR SHARE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status','review_required','reason','commission_not_found');
    END IF;

    v_provider := lower(btrim(coalesce(c.payment_provider,'')));
    IF v_provider NOT IN ('tbank','yookassa')
       OR c.partner_user_id IS NULL OR c.partner_user_id <= 0
       OR c.referred_user_id IS NULL OR c.referred_user_id <= 0
       OR c.partner_user_id = c.referred_user_id
       OR c.payment_amount_rub IS NULL OR c.payment_amount_rub <= 0
       OR c.purchased_tokens IS NULL OR c.purchased_tokens <= 0
       OR c.commission_amount_rub IS NULL OR c.commission_amount_rub <= 0
       OR round(c.commission_amount_rub,2) <> round(c.payment_amount_rub * 0.10,2)
       OR btrim(coalesce(c.status::text,'')) = '' THEN
        RETURN jsonb_build_object('status','review_required','reason','invalid_commission');
    END IF;

    SELECT count(*), min(r.partner_user_id)
      INTO v_ref_count, v_ref_partner
      FROM public.partner_referrals r
     WHERE r.referred_user_id = c.referred_user_id;
    IF v_ref_count <> 1 OR v_ref_partner <> c.partner_user_id THEN
        RETURN jsonb_build_object('status','review_required','reason','referral_not_unique');
    END IF;

    SELECT * INTO m FROM partner_rewards_private.reviewed_accounts
     WHERE partner_id = c.partner_user_id;
    IF NOT FOUND OR m.account_id <= 0 OR m.account_id = c.referred_user_id THEN
        RETURN jsonb_build_object('status','review_required','reason','partner_identity_not_reviewed');
    END IF;

    SELECT * INTO cash_review FROM partner_rewards_private.cash_exclusion_reviews
     WHERE commission_id = p_commission_id AND partner_id = c.partner_user_id;
    IF NOT FOUND OR cash_review.reviewed_by <= 0
       OR btrim(coalesce(cash_review.review_reference,'')) = ''
       OR cash_review.reviewed_at < now() - interval '180 days'
       OR cash_review.reviewed_at > now() + interval '30 seconds' THEN
        RETURN jsonb_build_object('status','review_required','reason','cash_exclusion_not_reviewed');
    END IF;

    -- The legacy payout table has no commission-level allocation relation.
    -- Any non-rejected payout therefore makes automatic attribution unsafe.
    IF EXISTS (
        SELECT 1 FROM public.partner_payouts p
         WHERE p.partner_user_id = c.partner_user_id
           AND lower(btrim(coalesce(p.status::text,''))) <> 'rejected'
    ) THEN
        RETURN jsonb_build_object('status','review_required','reason','payout_history_requires_allocation_review');
    END IF;

    SELECT b.available_balance_rub, b.pending_payout_balance_rub
      INTO v_balance
      FROM public.partner_balances b
     WHERE b.partner_user_id = c.partner_user_id
     FOR SHARE;
    IF NOT FOUND OR coalesce(v_balance.available_balance_rub,0) <> 0
       OR coalesce(v_balance.pending_payout_balance_rub,0) <> 0 THEN
        RETURN jsonb_build_object('status','review_required','reason','cash_balance_not_cleared');
    END IF;

    IF v_provider = 'tbank' THEN
        IF c.source_payment_id !~ '^tb-[0-9a-fA-F-]{36}$' THEN
            RETURN jsonb_build_object('status','review_required','reason','invalid_tbank_order_reference');
        END IF;
        v_order_id := substring(c.source_payment_id FROM 4)::uuid;
        SELECT o.bank_payment_id, o.amount_kopecks, o.tokens, o.user_id
          INTO v_payment_id, v_amount_kop, v_tokens, v_buyer
          FROM public.nabex_tbank_orders o
         WHERE o.id = v_order_id AND o.state = 'applied'
           AND coalesce(o.plan_code,'') = ''
         FOR SHARE;
    ELSE
        v_order_id := NULL;
        v_payment_id := btrim(c.source_payment_id);
        SELECT o.amount_rub * 100, o.tokens, o.user_id
          INTO v_amount_kop, v_tokens, v_buyer
          FROM public.yookassa_payment_intents o
         WHERE o.payment_id::text = v_payment_id
           AND o.state = 'applied' AND o.provider_status = 'succeeded'
           AND o.payment_type = 'topup' AND coalesce(o.plan_code,'') = ''
         FOR SHARE;
    END IF;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_payment_not_found');
    END IF;
    IF v_payment_id IS NULL OR btrim(v_payment_id) = ''
       OR v_amount_kop IS NULL OR v_tokens IS NULL OR v_buyer IS NULL THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_payment_fields_missing');
    END IF;
    IF v_buyer <> c.referred_user_id THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_buyer_mismatch');
    END IF;
    IF v_amount_kop <> round(c.payment_amount_rub * 100)::bigint THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_amount_mismatch');
    END IF;
    IF v_tokens <> c.purchased_tokens THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_token_mismatch');
    END IF;

    SELECT * INTO proof FROM partner_rewards_private.provider_refund_evidence
     WHERE provider = v_provider AND payment_id = v_payment_id
     FOR SHARE;
    IF NOT FOUND
       OR proof.provider_status IS DISTINCT FROM
          (CASE WHEN v_provider = 'tbank' THEN 'CONFIRMED' ELSE 'succeeded' END)
       OR proof.currency <> 'RUB'
       OR proof.gross_amount_kop <> v_amount_kop
       OR proof.refunded_amount_kop <> 0
       OR proof.verified_at < now() - interval '5 minutes'
       OR proof.verified_at > now() + interval '30 seconds' THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_evidence_missing_or_refunded');
    END IF;

    SELECT * INTO existing FROM partner_rewards_private.settlement
     WHERE commission_id = p_commission_id;
    IF FOUND THEN
        IF existing.provider = v_provider AND existing.payment_id = v_payment_id
           AND existing.order_id IS NOT DISTINCT FROM v_order_id
           AND existing.partner_id = c.partner_user_id
           AND existing.referred_id = c.referred_user_id
           AND existing.account_id = m.account_id
           AND existing.buyer_id = v_buyer
           AND existing.amount_kop = v_amount_kop
           AND existing.paid_tokens = v_tokens
           AND existing.bonus_tokens = 0
           AND existing.cash_excluded THEN
            RETURN jsonb_build_object('status','already_prepared','commission_id',p_commission_id);
        END IF;
        RETURN jsonb_build_object('status','review_required','reason','conflicting_settlement');
    END IF;

    INSERT INTO partner_rewards_private.settlement (
        commission_id, provider, payment_id, order_id, partner_id, referred_id,
        account_id, buyer_id, amount_kop, paid_tokens, bonus_tokens, refund_kop,
        cash_excluded, approved_status, evidence_id
    ) VALUES (
        p_commission_id, v_provider, v_payment_id, v_order_id, c.partner_user_id,
        c.referred_user_id, m.account_id, v_buyer, v_amount_kop, v_tokens, 0, 0,
        true, c.status::text, gen_random_uuid()
    );

    RETURN jsonb_build_object('status','prepared','commission_id',p_commission_id,
                              'provider',v_provider,'payment_id',v_payment_id);
EXCEPTION
    WHEN no_data_found OR too_many_rows OR invalid_text_representation THEN
        RETURN jsonb_build_object('status','review_required','reason','ambiguous_source_data');
END;
$$;

REVOKE ALL ON FUNCTION partner_rewards_private.prepare_settlement(uuid)
    FROM PUBLIC, anon, authenticated, service_role;

CREATE FUNCTION public.nabex_prepare_partner_token_settlement(p_commission_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    RETURN partner_rewards_private.prepare_settlement(p_commission_id);
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_prepare_partner_token_settlement(uuid)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_prepare_partner_token_settlement(uuid)
    TO service_role;


-- Narrow PostgREST bridge for the verified credit function. The private
-- function remains uncallable by browser roles; only the backend service role
-- may request a credit after the provider evidence has been refreshed.
CREATE FUNCTION public.nabex_credit_verified_partner_reward(p_commission_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $function$
DECLARE
    receipt partner_rewards_private.receipts;
BEGIN
    IF p_commission_id IS NULL THEN
        RAISE EXCEPTION 'commission_id is required';
    END IF;
    receipt := partner_rewards_private.credit_verified(p_commission_id);
    RETURN jsonb_build_object(
        'ok', true,
        'commission_id', p_commission_id,
        'credited_tokens', receipt.credited,
        'ledger_id', receipt.ledger_id
    );
END;
$function$;
REVOKE ALL ON FUNCTION public.nabex_credit_verified_partner_reward(uuid)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_credit_verified_partner_reward(uuid)
    TO service_role;

COMMIT;
