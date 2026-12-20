-- Candidate only, after partner_verified_purchase.sql. No automatic publication.
BEGIN;
CREATE TABLE partner_rewards_private.reviewed_accounts (
    partner_id bigint PRIMARY KEY CHECK (partner_id > 0),
    account_id bigint UNIQUE NOT NULL CHECK (account_id > 0),
    telegram_id bigint UNIQUE CHECK (telegram_id > 0),
    expected_count bigint NOT NULL CHECK (expected_count >= 0),
    expected_tenths bigint NOT NULL CHECK (expected_tenths >= 0),
    reviewed_at timestamptz NOT NULL
);
REVOKE ALL ON partner_rewards_private.reviewed_accounts FROM PUBLIC;

-- Only the backend may supply a verified identity. Never accept a client-selected id.
CREATE FUNCTION public.nabex_partner_reward_summary(p_channel text, p_identity bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    owner_row partner_rewards_private.reviewed_accounts;
    pending constant jsonb := '{"status":"review"}';
    n bigint;
    tenths numeric;
    credited numeric;
    valid boolean;
BEGIN
    SELECT * INTO owner_row FROM partner_rewards_private.reviewed_accounts m
    WHERE (p_channel='workspace' AND m.partner_id=p_identity)
       OR (p_channel='telegram' AND m.telegram_id=p_identity AND EXISTS (
           SELECT 1 FROM public.workspace_accounts w
           WHERE w.id=m.partner_id AND w.telegram_user_id=p_identity
       ));
    IF NOT FOUND THEN RETURN pending; END IF;

    SELECT count(*), coalesce(sum(s.paid_tokens),0), coalesce(sum(r.credited),0),
           bool_and(coalesce(
               s.account_id=owner_row.account_id AND s.refund_kop=0 AND s.cash_excluded
               AND a.provider=s.provider AND a.payment_id=s.payment_id
               AND a.account_id=s.account_id AND a.buyer_id=s.buyer_id
               AND a.net_paid_tokens=s.paid_tokens AND r.commission_id IS NOT NULL
               AND c.partner_user_id=s.partner_id AND c.referred_user_id=s.referred_id
               AND c.status::text=s.approved_status AND c.payment_provider=s.provider
               AND c.source_payment_id=(CASE WHEN s.provider='tbank' THEN 'tb-' || s.order_id::text ELSE s.payment_id END)
               AND c.payment_amount_rub*100=s.amount_kop
               AND c.purchased_tokens=s.paid_tokens::bigint+s.bonus_tokens
               AND (r.credited=0 OR (l.telegram_user_id=s.account_id
                   AND l.ref_id=s.commission_id AND l.delta_tokens=r.credited
                   AND l.reason='partner_token_reward')),false))
    INTO n,tenths,credited,valid
    FROM partner_rewards_private.settlement s
    LEFT JOIN partner_rewards_private.approved a USING (commission_id)
    LEFT JOIN partner_rewards_private.receipts r USING (commission_id)
    LEFT JOIN public.bot_balance_ledger l ON l.id=r.ledger_id
    LEFT JOIN public.partner_commissions c ON c.id=s.commission_id
    WHERE s.partner_id=owner_row.partner_id;

    IF n<>owner_row.expected_count OR tenths<>owner_row.expected_tenths
       OR (n>0 AND valid IS NOT TRUE) OR credited<>trunc(tenths/10)
       OR (SELECT count(*) FROM partner_rewards_private.approved a
           WHERE a.account_id=owner_row.account_id)<>n
       OR coalesce((SELECT k.tenths FROM partner_rewards_private.carry k
                    WHERE k.account_id=owner_row.account_id),CASE WHEN mod(tenths,10)=0 THEN 0 ELSE -1 END)<>mod(tenths,10)
       OR EXISTS (SELECT 1 FROM public.partner_payouts p
                  WHERE p.partner_user_id=owner_row.partner_id AND p.status IN ('pending','processing'))
    THEN RETURN pending; END IF;
    RETURN jsonb_build_object('status','ready','earned_tokens',credited::bigint,
        'credited_tokens',credited::bigint,'carry_tenths',mod(tenths,10)::int);
END $$;
REVOKE ALL ON FUNCTION public.nabex_partner_reward_summary(text,bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_partner_reward_summary(text,bigint) TO service_role;
COMMIT;
