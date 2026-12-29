-- Apply after partner_token_purchase_events.sql. No enrollment or balance changes.
BEGIN;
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
        OR (p_channel='telegram' AND m.telegram_id=p_identity AND (
            EXISTS (SELECT 1 FROM public.workspace_accounts w
                     WHERE w.id=m.partner_id AND w.telegram_user_id=p_identity)
            OR (m.partner_id=p_identity AND m.account_id=p_identity
                AND NOT EXISTS (SELECT 1 FROM public.workspace_accounts w
                                 WHERE w.id=p_identity OR w.telegram_user_id=p_identity)
                AND EXISTS (SELECT 1 FROM public.bot_user_balance b
                             WHERE b.telegram_user_id=p_identity))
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
COMMIT;
