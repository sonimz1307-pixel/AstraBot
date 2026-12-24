-- Offline candidate only. Apply after partner_credit_candidate.sql,
-- partner_verified_purchase.sql and partner_reward_summary.sql.
-- This is the token-mode event source; it deliberately does not read or write
-- partner_commissions, partner_balances, or partner_payouts as reward ledgers.
BEGIN;

CREATE TABLE partner_rewards_private.cash_exclusion_reviews_by_partner (
    partner_id bigint PRIMARY KEY CHECK (partner_id > 0),
    reviewed_by bigint NOT NULL CHECK (reviewed_by > 0),
    review_reference text NOT NULL CHECK (btrim(review_reference) <> ''),
    reviewed_at timestamptz NOT NULL
);
REVOKE ALL ON partner_rewards_private.cash_exclusion_reviews_by_partner
    FROM PUBLIC, anon, authenticated, service_role;

CREATE TABLE partner_rewards_private.token_purchase_events (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider text NOT NULL CHECK (provider IN ('tbank','yookassa')),
    payment_id text NOT NULL CHECK (btrim(payment_id) <> ''),
    order_id uuid,
    partner_id bigint NOT NULL CHECK (partner_id > 0),
    buyer_id bigint NOT NULL CHECK (buyer_id > 0 AND buyer_id <> partner_id),
    account_id bigint NOT NULL CHECK (account_id > 0),
    amount_kop bigint NOT NULL CHECK (amount_kop > 0),
    paid_tokens integer NOT NULL CHECK (paid_tokens > 0),
    purchase_type text NOT NULL CHECK (purchase_type = 'topup'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider,payment_id),
    CHECK ((provider='tbank' AND order_id IS NOT NULL)
        OR (provider='yookassa' AND order_id IS NULL))
);
REVOKE ALL ON partner_rewards_private.token_purchase_events
    FROM PUBLIC, anon, authenticated, service_role;
CREATE INDEX token_purchase_events_refund_audit_due_idx
    ON partner_rewards_private.token_purchase_events (created_at,event_id);

CREATE FUNCTION partner_rewards_private.prepare_token_purchase(
    p_provider text, p_payment_id text
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, partner_rewards_private, public
AS $$
DECLARE
    v_provider text := lower(btrim(coalesce(p_provider,'')));
    v_payment_id text := btrim(coalesce(p_payment_id,''));
    v_order_id uuid;
    v_buyer bigint;
    v_amount_kop bigint;
    v_tokens integer;
    v_state text;
    v_plan text;
    v_type text;
    v_partner bigint;
    v_ref_count bigint;
    v_profile_status text;
    v_account bigint;
    v_reviewed_by bigint;
    v_reviewed_at timestamptz;
    v_review_reference text;
    v_balance record;
    v_has_balance boolean := false;
    v_existing partner_rewards_private.token_purchase_events;
    v_event partner_rewards_private.token_purchase_events;
    v_proof partner_rewards_private.provider_refund_evidence;
    v_count bigint;
BEGIN
    IF v_provider NOT IN ('tbank','yookassa') OR v_payment_id='' THEN
        RETURN jsonb_build_object('status','review_required','reason','invalid_payment_identity');
    END IF;

    IF v_provider='tbank' THEN
        SELECT count(*) INTO v_count FROM public.nabex_tbank_orders
         WHERE bank_payment_id::text=v_payment_id;
        IF v_count<>1 THEN
            RETURN jsonb_build_object('status','review_required','reason','tbank_order_not_unique');
        END IF;
        SELECT id,user_id,amount_kopecks,tokens,state::text,coalesce(plan_code,'')
          INTO v_order_id,v_buyer,v_amount_kop,v_tokens,v_state,v_plan
          FROM public.nabex_tbank_orders WHERE bank_payment_id::text=v_payment_id;
        v_type := 'topup';
    ELSE
        SELECT count(*) INTO v_count FROM public.yookassa_payment_intents
         WHERE payment_id::text=v_payment_id;
        IF v_count<>1 THEN
            RETURN jsonb_build_object('status','review_required','reason','yookassa_intent_not_unique');
        END IF;
        SELECT user_id,round(amount_rub*100)::bigint,tokens,state::text,
               coalesce(plan_code,''),lower(coalesce(payment_type,'')),
               lower(coalesce(provider_status,''))
          INTO v_buyer,v_amount_kop,v_tokens,v_state,v_plan,v_type,v_profile_status
          FROM public.yookassa_payment_intents WHERE payment_id::text=v_payment_id;
    END IF;

    IF v_state IS DISTINCT FROM 'applied' OR v_plan<>'' OR v_type<>'topup'
       OR (v_provider='tbank' AND v_order_id IS NULL)
       OR v_buyer IS NULL OR v_buyer<=0 OR v_amount_kop IS NULL OR v_amount_kop<=0
       OR v_tokens IS NULL OR v_tokens<=0
       OR (v_provider='yookassa' AND v_profile_status<>'succeeded') THEN
        RETURN jsonb_build_object('status','review_required','reason','payment_not_eligible_topup');
    END IF;

    IF EXISTS (SELECT 1 FROM public.partner_commissions c
               WHERE c.source_payment_id IN (v_payment_id, 'tb-' || v_order_id::text, v_order_id::text)) THEN
        RETURN jsonb_build_object('status','review_required','reason','legacy_payment_already_rewarded');
    END IF;

    SELECT count(*),min(r.partner_user_id)
      INTO v_ref_count,v_partner
      FROM public.partner_referrals r WHERE r.referred_user_id=v_buyer;
    IF v_ref_count<>1 OR v_partner IS NULL OR v_partner<=0 OR v_partner=v_buyer THEN
        IF v_provider='tbank' AND v_ref_count=0 THEN
            RETURN jsonb_build_object('status','skipped','reason','no_referral');
        END IF;
        RETURN jsonb_build_object('status','review_required','reason','referral_not_unique');
    END IF;

    SELECT lower(coalesce(status,'active')) INTO v_profile_status
      FROM public.partner_profiles WHERE user_id=v_partner;
    IF NOT FOUND OR v_profile_status<>'active' THEN
        RETURN jsonb_build_object('status','review_required','reason','partner_not_active');
    END IF;

    SELECT account_id INTO v_account
      FROM partner_rewards_private.reviewed_accounts WHERE partner_id=v_partner;
    IF NOT FOUND OR v_account IS NULL OR v_account<=0 OR v_account=v_buyer THEN
        RETURN jsonb_build_object('status','review_required','reason','partner_identity_not_reviewed');
    END IF;

    SELECT reviewed_by,review_reference,reviewed_at
      INTO v_reviewed_by,v_review_reference,v_reviewed_at
      FROM partner_rewards_private.cash_exclusion_reviews_by_partner
     WHERE partner_id=v_partner;
    IF NOT FOUND OR v_reviewed_by IS NULL OR v_reviewed_by<=0
       OR btrim(coalesce(v_review_reference,''))=''
       OR v_reviewed_at<now()-interval '180 days'
       OR v_reviewed_at>now()+interval '30 seconds' THEN
        RETURN jsonb_build_object('status','review_required','reason','cash_exclusion_not_reviewed');
    END IF;

    SELECT available_balance_rub,pending_payout_balance_rub,
           earned_total_rub,paid_total_rub
      INTO v_balance
      FROM public.partner_balances WHERE partner_user_id=v_partner FOR SHARE;
    v_has_balance := FOUND;
    IF v_has_balance THEN
        IF coalesce(v_balance.available_balance_rub,0)<>0
           OR coalesce(v_balance.pending_payout_balance_rub,0)<>0
           OR coalesce(v_balance.earned_total_rub,0)<>coalesce(v_balance.paid_total_rub,0) THEN
            RETURN jsonb_build_object('status','review_required','reason','cash_liability_not_cleared');
        END IF;
    ELSE
        IF EXISTS (SELECT 1 FROM public.partner_commissions c WHERE c.partner_user_id=v_partner)
           OR EXISTS (SELECT 1 FROM public.partner_payouts p WHERE p.partner_user_id=v_partner) THEN
            RETURN jsonb_build_object('status','review_required','reason','legacy_cash_history_without_balance');
        END IF;
    END IF;
    IF EXISTS (SELECT 1 FROM public.partner_payouts p
               WHERE p.partner_user_id=v_partner
                 AND lower(btrim(coalesce(p.status::text,''))) IN ('pending','processing')) THEN
        RETURN jsonb_build_object('status','review_required','reason','cash_payout_in_progress');
    END IF;

    SELECT * INTO v_proof FROM partner_rewards_private.provider_refund_evidence
     WHERE provider=v_provider AND payment_id=v_payment_id FOR SHARE;
    IF NOT FOUND
       OR v_proof.provider_status IS DISTINCT FROM
          (CASE WHEN v_provider='tbank' THEN 'CONFIRMED' ELSE 'succeeded' END)
       OR v_proof.currency<>'RUB' OR v_proof.gross_amount_kop<>v_amount_kop
       OR v_proof.refund_detected IS TRUE OR v_proof.refunded_amount_kop<>0
       OR v_proof.verified_at<now()-interval '5 minutes'
       OR v_proof.verified_at>now()+interval '30 seconds' THEN
        RETURN jsonb_build_object('status','review_required','reason','provider_evidence_missing_or_refunded');
    END IF;

    SELECT * INTO v_existing FROM partner_rewards_private.token_purchase_events
     WHERE provider=v_provider AND payment_id=v_payment_id;
    IF FOUND THEN
        IF v_existing.partner_id=v_partner AND v_existing.buyer_id=v_buyer
           AND v_existing.account_id=v_account AND v_existing.amount_kop=v_amount_kop
           AND v_existing.paid_tokens=v_tokens
           AND v_existing.order_id IS NOT DISTINCT FROM v_order_id
           AND v_existing.purchase_type='topup' THEN
            RETURN jsonb_build_object('status','already_prepared','event_id',v_existing.event_id);
        END IF;
        RETURN jsonb_build_object('status','review_required','reason','conflicting_token_purchase_event');
    END IF;

    INSERT INTO partner_rewards_private.token_purchase_events
        (provider,payment_id,order_id,partner_id,buyer_id,account_id,
         amount_kop,paid_tokens,purchase_type)
    VALUES
        (v_provider,v_payment_id,v_order_id,v_partner,v_buyer,v_account,
         v_amount_kop,v_tokens,'topup')
    ON CONFLICT (provider,payment_id) DO NOTHING
    RETURNING * INTO v_event;

    IF NOT FOUND THEN
        SELECT * INTO v_existing FROM partner_rewards_private.token_purchase_events
         WHERE provider=v_provider AND payment_id=v_payment_id;
        IF FOUND AND v_existing.partner_id=v_partner AND v_existing.buyer_id=v_buyer
           AND v_existing.account_id=v_account AND v_existing.amount_kop=v_amount_kop
           AND v_existing.paid_tokens=v_tokens
           AND v_existing.order_id IS NOT DISTINCT FROM v_order_id
           AND v_existing.purchase_type='topup' THEN
            RETURN jsonb_build_object('status','already_prepared','event_id',v_existing.event_id);
        END IF;
        RETURN jsonb_build_object('status','review_required','reason','conflicting_token_purchase_event');
    END IF;

    RETURN jsonb_build_object('status','prepared','event_id',v_event.event_id,
                              'provider',v_provider,'payment_id',v_payment_id,
                              'paid_tokens',v_tokens);
END;
$$;
REVOKE ALL ON FUNCTION partner_rewards_private.prepare_token_purchase(text,text)
    FROM PUBLIC, anon, authenticated, service_role;

CREATE FUNCTION partner_rewards_private.credit_token_purchase_verified(
    p_provider text, p_payment_id text
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, partner_rewards_private, public
AS $$
DECLARE
    v_provider text := lower(btrim(coalesce(p_provider,'')));
    v_payment_id text := btrim(coalesce(p_payment_id,''));
    e partner_rewards_private.token_purchase_events;
    proof partner_rewards_private.provider_refund_evidence;
    v_state text;
    v_plan text;
    v_type text;
    v_provider_status text;
    v_buyer bigint;
    v_amount_kop bigint;
    v_tokens integer;
    v_order_id uuid;
    v_partner bigint;
    v_account bigint;
    v_receipt partner_rewards_private.receipts;
    v_prior partner_rewards_private.approved;
    v_cash_review partner_rewards_private.cash_exclusion_reviews_by_partner;
    v_balance record;
    v_has_balance boolean := false;
    v_profile_status text;
    v_count bigint;
BEGIN
    SELECT * INTO STRICT e FROM partner_rewards_private.token_purchase_events
     WHERE provider=v_provider AND payment_id=v_payment_id FOR UPDATE;

    -- Refresh is performed by the trusted Python reconciler before this RPC.
    -- Re-check the fresh normalized provider evidence on every credit and replay.
    SELECT * INTO STRICT proof FROM partner_rewards_private.provider_refund_evidence
     WHERE provider=e.provider AND payment_id=e.payment_id FOR SHARE;
    IF proof.provider_status IS DISTINCT FROM
          (CASE WHEN e.provider='tbank' THEN 'CONFIRMED' ELSE 'succeeded' END)
       OR proof.currency<>'RUB' OR proof.gross_amount_kop<>e.amount_kop
       OR (proof.refund_detected IS TRUE OR proof.refunded_amount_kop<>0)
       OR proof.verified_at<now()-interval '5 minutes'
       OR proof.verified_at>now()+interval '30 seconds' THEN
        RAISE EXCEPTION 'Provider payment/refund evidence is invalid or stale';
    END IF;

    IF e.provider='tbank' THEN
        SELECT count(*) INTO v_count FROM public.nabex_tbank_orders
         WHERE id=e.order_id AND bank_payment_id::text=e.payment_id;
        IF v_count<>1 THEN RAISE EXCEPTION 'T-Bank source order is not unique'; END IF;
        SELECT user_id,amount_kopecks,tokens,state::text,coalesce(plan_code,'')
          INTO v_buyer,v_amount_kop,v_tokens,v_state,v_plan
          FROM public.nabex_tbank_orders WHERE id=e.order_id AND bank_payment_id::text=e.payment_id
          FOR SHARE;
        v_type:='topup';
        v_provider_status:='CONFIRMED';
    ELSE
        SELECT count(*) INTO v_count FROM public.yookassa_payment_intents
         WHERE payment_id::text=e.payment_id;
        IF v_count<>1 THEN RAISE EXCEPTION 'YooKassa source intent is not unique'; END IF;
        SELECT user_id,round(amount_rub*100)::bigint,tokens,state::text,
               coalesce(plan_code,''),lower(coalesce(payment_type,'')),
               lower(coalesce(provider_status,''))
          INTO v_buyer,v_amount_kop,v_tokens,v_state,v_plan,v_type,v_provider_status
          FROM public.yookassa_payment_intents WHERE payment_id::text=e.payment_id FOR SHARE;
    END IF;

    IF v_state IS DISTINCT FROM 'applied' OR v_plan<>'' OR v_type<>'topup'
       OR (e.provider='yookassa' AND v_provider_status<>'succeeded')
       OR v_buyer IS DISTINCT FROM e.buyer_id
       OR v_amount_kop IS DISTINCT FROM e.amount_kop
       OR v_tokens IS DISTINCT FROM e.paid_tokens THEN
        RAISE EXCEPTION 'Payment source changed after token event preparation';
    END IF;

    IF EXISTS (SELECT 1 FROM public.partner_commissions c
               WHERE c.source_payment_id IN (e.payment_id, 'tb-' || e.order_id::text, e.order_id::text)) THEN
        RAISE EXCEPTION 'Payment already has a legacy cash commission';
    END IF;

    SELECT count(*),min(r.partner_user_id) INTO v_count,v_partner
      FROM public.partner_referrals r WHERE r.referred_user_id=e.buyer_id;
    IF v_count<>1 OR v_partner IS DISTINCT FROM e.partner_id THEN
        RAISE EXCEPTION 'Referral binding changed after token event preparation';
    END IF;
    SELECT account_id INTO v_account FROM partner_rewards_private.reviewed_accounts
     WHERE partner_id=e.partner_id;
    IF NOT FOUND OR v_account<>e.account_id THEN
        RAISE EXCEPTION 'Reviewed partner account mapping changed';
    END IF;
    SELECT lower(coalesce(status,'active')) INTO v_profile_status
      FROM public.partner_profiles WHERE user_id=e.partner_id;
    IF NOT FOUND OR v_profile_status<>'active' THEN
        RAISE EXCEPTION 'Partner is no longer active';
    END IF;

    -- Re-check cash exclusion at credit time too: a payout/liability may have
    -- appeared after preparation. Never cross-credit a partner with RUB due.
    SELECT * INTO v_cash_review
      FROM partner_rewards_private.cash_exclusion_reviews_by_partner
     WHERE partner_id=e.partner_id;
    IF NOT FOUND OR v_cash_review.reviewed_by<=0
       OR btrim(coalesce(v_cash_review.review_reference,''))=''
       OR v_cash_review.reviewed_at<now()-interval '180 days'
       OR v_cash_review.reviewed_at>now()+interval '30 seconds' THEN
        RAISE EXCEPTION 'Cash exclusion review is missing or stale';
    END IF;
    SELECT available_balance_rub,pending_payout_balance_rub,
           earned_total_rub,paid_total_rub
      INTO v_balance FROM public.partner_balances
     WHERE partner_user_id=e.partner_id FOR SHARE;
    v_has_balance := FOUND;
    IF v_has_balance THEN
        IF coalesce(v_balance.available_balance_rub,0)<>0
           OR coalesce(v_balance.pending_payout_balance_rub,0)<>0
           OR coalesce(v_balance.earned_total_rub,0)<>coalesce(v_balance.paid_total_rub,0) THEN
            RAISE EXCEPTION 'Partner has uncleared cash liability';
        END IF;
    ELSE
        IF EXISTS (SELECT 1 FROM public.partner_commissions c WHERE c.partner_user_id=e.partner_id)
           OR EXISTS (SELECT 1 FROM public.partner_payouts p WHERE p.partner_user_id=e.partner_id) THEN
            RAISE EXCEPTION 'Legacy cash history requires review';
        END IF;
    END IF;
    IF EXISTS (SELECT 1 FROM public.partner_payouts p
               WHERE p.partner_user_id=e.partner_id
                 AND lower(btrim(coalesce(p.status::text,''))) IN ('pending','processing')) THEN
        RAISE EXCEPTION 'Cash payout is in progress';
    END IF;

    SELECT * INTO v_prior FROM partner_rewards_private.approved
     WHERE commission_id=e.event_id;
    IF FOUND THEN
        IF v_prior.provider<>e.provider OR v_prior.payment_id<>e.payment_id
           OR v_prior.account_id<>e.account_id OR v_prior.buyer_id<>e.buyer_id
           OR v_prior.net_paid_tokens<>e.paid_tokens THEN
            RAISE EXCEPTION 'Conflicting token purchase approval replay';
        END IF;
    ELSE
        INSERT INTO partner_rewards_private.approved
            (commission_id,provider,payment_id,account_id,buyer_id,net_paid_tokens)
        VALUES (e.event_id,e.provider,e.payment_id,e.account_id,e.buyer_id,e.paid_tokens);
    END IF;

    v_receipt := partner_rewards_private.credit(e.event_id);
    RETURN jsonb_build_object('ok',true,'event_id',e.event_id,
        'provider',e.provider,'payment_id',e.payment_id,
        'credited_tokens',v_receipt.credited,'ledger_id',v_receipt.ledger_id);
END;
$$;
REVOKE ALL ON FUNCTION partner_rewards_private.credit_token_purchase_verified(text,text)
    FROM PUBLIC, anon, authenticated, service_role;

CREATE FUNCTION public.nabex_prepare_partner_token_purchase(
    p_provider text, p_payment_id text
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    RETURN partner_rewards_private.prepare_token_purchase(p_provider,p_payment_id);
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_prepare_partner_token_purchase(text,text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_prepare_partner_token_purchase(text,text)
    TO service_role;

CREATE FUNCTION public.nabex_credit_verified_partner_purchase(
    p_provider text, p_payment_id text
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    RETURN partner_rewards_private.credit_token_purchase_verified(p_provider,p_payment_id);
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_credit_verified_partner_purchase(text,text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_credit_verified_partner_purchase(text,text)
    TO service_role;

-- Replace the earlier settlement-based dashboard summary with the separate
-- token-purchase event source. Existing UI callers keep the same RPC contract.
CREATE OR REPLACE FUNCTION public.nabex_partner_reward_summary(p_channel text, p_identity bigint)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    owner_row partner_rewards_private.reviewed_accounts;
    pending constant jsonb := '{"status":"review"}';
    n bigint;
    paid_tenths numeric;
    credited numeric;
    valid boolean;
    cash_review partner_rewards_private.cash_exclusion_reviews_by_partner;
    balance record;
    has_balance boolean := false;
BEGIN
    SELECT * INTO owner_row
      FROM partner_rewards_private.reviewed_accounts m
     WHERE (p_channel='workspace' AND m.partner_id=p_identity)
        OR (p_channel='telegram' AND m.telegram_id=p_identity AND EXISTS (
            SELECT 1 FROM public.workspace_accounts w
             WHERE w.id=m.partner_id AND w.telegram_user_id=p_identity
        ));
    IF NOT FOUND THEN RETURN pending; END IF;

    SELECT * INTO cash_review
      FROM partner_rewards_private.cash_exclusion_reviews_by_partner
     WHERE partner_id=owner_row.partner_id;
    IF NOT FOUND OR cash_review.reviewed_by<=0
       OR btrim(coalesce(cash_review.review_reference,''))=''
       OR cash_review.reviewed_at<now()-interval '180 days'
       OR cash_review.reviewed_at>now()+interval '30 seconds' THEN
        RETURN pending;
    END IF;

    SELECT available_balance_rub,pending_payout_balance_rub,
           earned_total_rub,paid_total_rub
      INTO balance FROM public.partner_balances
     WHERE partner_user_id=owner_row.partner_id;
    has_balance := FOUND;
    IF has_balance THEN
        IF coalesce(balance.available_balance_rub,0)<>0
           OR coalesce(balance.pending_payout_balance_rub,0)<>0
           OR coalesce(balance.earned_total_rub,0)<>coalesce(balance.paid_total_rub,0) THEN
            RETURN pending;
        END IF;
    ELSE
        IF EXISTS (SELECT 1 FROM public.partner_commissions c
                   WHERE c.partner_user_id=owner_row.partner_id)
           OR EXISTS (SELECT 1 FROM public.partner_payouts p
                      WHERE p.partner_user_id=owner_row.partner_id) THEN
            RETURN pending;
        END IF;
    END IF;
    IF EXISTS (SELECT 1 FROM public.partner_payouts p
               WHERE p.partner_user_id=owner_row.partner_id
                 AND lower(btrim(coalesce(p.status::text,''))) IN ('pending','processing')) THEN
        RETURN pending;
    END IF;

    SELECT count(*),coalesce(sum(e.paid_tokens),0),coalesce(sum(r.credited),0),
           bool_and(coalesce(
             e.partner_id=owner_row.partner_id
             AND e.account_id=owner_row.account_id
             AND e.purchase_type='topup'
             AND a.provider=e.provider AND a.payment_id=e.payment_id
             AND a.account_id=e.account_id AND a.buyer_id=e.buyer_id
             AND a.net_paid_tokens=e.paid_tokens
             AND proof.provider_status=CASE WHEN e.provider='tbank' THEN 'CONFIRMED' ELSE 'succeeded' END
             AND proof.currency='RUB' AND proof.gross_amount_kop=e.amount_kop
             AND proof.refund_detected IS FALSE
             AND proof.refunded_amount_kop=0
             AND proof.verified_at>=now()-interval '5 minutes'
             AND proof.verified_at<=now()+interval '30 seconds'
             AND r.commission_id IS NOT NULL
             AND (r.credited=0 AND r.ledger_id IS NULL OR
                  r.credited>0 AND l.telegram_user_id=e.account_id
                    AND l.ref_id=e.event_id AND l.delta_tokens=r.credited
                    AND l.reason='partner_token_reward'),false))
      INTO n,paid_tenths,credited,valid
      FROM partner_rewards_private.token_purchase_events e
      LEFT JOIN partner_rewards_private.approved a ON a.commission_id=e.event_id
      LEFT JOIN partner_rewards_private.receipts r ON r.commission_id=e.event_id
      LEFT JOIN partner_rewards_private.provider_refund_evidence proof
        ON proof.provider=e.provider AND proof.payment_id=e.payment_id
      LEFT JOIN public.bot_balance_ledger l ON l.id=r.ledger_id
     WHERE e.partner_id=owner_row.partner_id;

    IF n<>owner_row.expected_count OR paid_tenths<>owner_row.expected_tenths
       OR (n>0 AND valid IS NOT TRUE)
       OR credited<>trunc(paid_tenths/10)
       OR (SELECT count(*) FROM partner_rewards_private.approved a
            JOIN partner_rewards_private.token_purchase_events e ON e.event_id=a.commission_id
           WHERE e.partner_id=owner_row.partner_id)<>n
       OR (SELECT count(*) FROM partner_rewards_private.approved a
           WHERE a.account_id=owner_row.account_id
             AND NOT EXISTS (SELECT 1 FROM partner_rewards_private.token_purchase_events e
                             WHERE e.event_id=a.commission_id))>0
       OR coalesce((SELECT k.tenths FROM partner_rewards_private.carry k
                    WHERE k.account_id=owner_row.account_id),
                   CASE WHEN mod(paid_tenths,10)=0 THEN 0 ELSE -1 END)<>mod(paid_tenths,10) THEN
        RETURN pending;
    END IF;

    RETURN jsonb_build_object('status','ready','earned_tokens',credited::bigint,
        'credited_tokens',credited::bigint,'carry_tenths',mod(paid_tenths,10)::int);
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_partner_reward_summary(text,bigint)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_partner_reward_summary(text,bigint)
    TO service_role;

-- Bounded service-role queue for periodic post-credit refund reconciliation.
-- Old/missing evidence is surfaced first; a failed refresh remains due and retries.
CREATE FUNCTION public.nabex_list_partner_token_payments_for_refund_audit(
    p_limit integer DEFAULT 100
) RETURNS TABLE(provider text,payment_id text,order_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT e.provider,e.payment_id,e.order_id
      FROM partner_rewards_private.token_purchase_events e
      LEFT JOIN partner_rewards_private.provider_refund_evidence proof
        ON proof.provider=e.provider AND proof.payment_id=e.payment_id
     WHERE proof.verified_at IS NULL
        OR (proof.verified_at < now()-interval '2 minutes'
            AND proof.refund_detected IS NOT TRUE
            AND proof.refunded_amount_kop=0)
     ORDER BY proof.verified_at ASC NULLS FIRST,e.created_at ASC
     LIMIT greatest(1,least(coalesce(p_limit,100),500));
$$;
REVOKE ALL ON FUNCTION public.nabex_list_partner_token_payments_for_refund_audit(integer)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_list_partner_token_payments_for_refund_audit(integer)
    TO service_role;

COMMIT;
