-- Offline extension to partner_credit_candidate.sql. No API grants.
-- Sealed evidence is a prerequisite, never derived from webhook metadata.
-- One row per eligible purchase after canonical account mapping, provider
-- settlement, exclusion of cash obligations and review of prior payouts.
-- Historical split payouts and partial refunds stay outside this path.
BEGIN;
CREATE TABLE partner_rewards_private.settlement (
    commission_id uuid PRIMARY KEY,
    provider text NOT NULL CHECK (provider IN ('tbank','yookassa')),
    payment_id text NOT NULL CHECK (btrim(payment_id) <> ''),
    order_id uuid,
    partner_id bigint NOT NULL CHECK (partner_id > 0),
    referred_id bigint NOT NULL CHECK (referred_id > 0 AND referred_id <> partner_id),
    account_id bigint NOT NULL CHECK (account_id > 0),
    buyer_id bigint NOT NULL CHECK (buyer_id > 0 AND account_id <> buyer_id),
    amount_kop bigint NOT NULL CHECK (amount_kop > 0),
    paid_tokens integer NOT NULL CHECK (paid_tokens > 0),
    bonus_tokens integer NOT NULL CHECK (bonus_tokens >= 0),
    refund_kop bigint NOT NULL CHECK (refund_kop >= 0),
    cash_excluded boolean NOT NULL,
    approved_status text NOT NULL CHECK (btrim(approved_status) <> ''),
    evidence_id uuid NOT NULL UNIQUE,
    UNIQUE (provider,payment_id),
    CHECK ((provider = 'tbank' AND order_id IS NOT NULL) OR (provider = 'yookassa' AND order_id IS NULL))
);
REVOKE ALL ON partner_rewards_private.settlement FROM PUBLIC;

-- A settlement snapshot is not refund evidence. A trusted provider reconciler
-- must write a fresh, provider-authenticated observation before token credit.
-- Keep only normalized financial fields; never persist credentials or raw payloads.
CREATE TABLE partner_rewards_private.provider_refund_evidence (
    provider text NOT NULL CHECK (provider IN ('tbank','yookassa')),
    payment_id text NOT NULL CHECK (btrim(payment_id) <> ''),
    provider_status text NOT NULL CHECK (btrim(provider_status) <> ''),
    currency text NOT NULL CHECK (currency = 'RUB'),
    gross_amount_kop bigint NOT NULL CHECK (gross_amount_kop > 0),
    refunded_amount_kop bigint NOT NULL CHECK (refunded_amount_kop >= 0),
    refund_detected boolean NOT NULL DEFAULT false,
    verified_at timestamptz NOT NULL,
    provider_updated_at timestamptz,
    PRIMARY KEY (provider,payment_id),
    CHECK (refunded_amount_kop <= gross_amount_kop)
);
REVOKE ALL ON partner_rewards_private.provider_refund_evidence FROM PUBLIC;
CREATE INDEX provider_refund_evidence_audit_due_idx
    ON partner_rewards_private.provider_refund_evidence (verified_at)
    WHERE refund_detected = false;

CREATE FUNCTION partner_rewards_private.credit_verified(cid uuid)
RETURNS partner_rewards_private.receipts
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE
    e partner_rewards_private.settlement;
    prior partner_rewards_private.receipts;
    proof partner_rewards_private.provider_refund_evidence;
    ref text;
    matched bigint;
BEGIN
    SELECT * INTO STRICT e FROM partner_rewards_private.settlement
        WHERE commission_id = cid FOR UPDATE;
    SELECT * INTO prior FROM partner_rewards_private.receipts WHERE commission_id = cid;

    -- Re-check provider-authenticated refund state on every invocation, including
    -- idempotent replays. A prior receipt prevents double credit, but must never
    -- hide a refund/reversal that happened after the original credit.
    -- The evidence writer must call T-Bank GetState or YooKassa payment API;
    -- local order state and the original settlement snapshot are insufficient.
    SELECT * INTO STRICT proof
        FROM partner_rewards_private.provider_refund_evidence
        WHERE provider = e.provider AND payment_id = e.payment_id
        FOR SHARE;
    IF proof.provider_status IS DISTINCT FROM
            (CASE WHEN e.provider = 'tbank' THEN 'CONFIRMED' ELSE 'succeeded' END)
        OR proof.currency <> 'RUB'
        OR proof.gross_amount_kop <> e.amount_kop
        OR proof.refund_detected IS TRUE
        OR proof.refunded_amount_kop <> 0
        OR proof.verified_at < now() - interval '5 minutes'
        OR proof.verified_at > now() + interval '30 seconds' THEN
        RAISE EXCEPTION 'Provider payment/refund evidence is invalid or stale';
    END IF;

    IF prior.commission_id IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM partner_rewards_private.approved a
            WHERE a.commission_id = cid AND a.provider = e.provider AND a.payment_id = e.payment_id
            AND a.account_id = e.account_id AND a.buyer_id = e.buyer_id
            AND a.net_paid_tokens = e.paid_tokens) THEN
            RAISE EXCEPTION 'Conflicting replay';
        END IF;
        RETURN prior;
    END IF;

    IF NOT e.cash_excluded OR e.refund_kop <> 0 THEN
        RAISE EXCEPTION 'Settlement requires review';
    END IF;
    ref := CASE WHEN e.provider = 'tbank' THEN 'tb-' || e.order_id::text ELSE e.payment_id END;
    SELECT r.partner_user_id INTO STRICT matched FROM public.partner_referrals r
        WHERE r.referred_user_id = e.referred_id FOR SHARE;
    IF matched <> e.partner_id OR matched IS NULL THEN
        RAISE EXCEPTION 'Referral mismatch';
    END IF;
    SELECT c.partner_user_id INTO STRICT matched FROM public.partner_commissions c
        WHERE c.payment_provider = e.provider AND c.source_payment_id = ref
        AND c.id = cid AND c.referred_user_id = e.referred_id
        AND c.payment_amount_rub * 100 = e.amount_kop
        AND c.purchased_tokens = e.paid_tokens::bigint + e.bonus_tokens
        AND c.status::text = e.approved_status AND c.commission_amount_rub > 0 FOR SHARE;
    IF matched IS DISTINCT FROM e.partner_id OR EXISTS (
        SELECT 1 FROM public.partner_commissions c WHERE c.id <> cid
        AND lower(trim(c.payment_provider)) = e.provider
        AND lower(trim(c.source_payment_id)) = ref
    ) THEN RAISE EXCEPTION 'Ambiguous commission'; END IF;

    IF e.provider = 'tbank' THEN
        SELECT o.user_id INTO STRICT matched FROM public.nabex_tbank_orders o
            WHERE o.id = e.order_id AND o.bank_payment_id = e.payment_id AND o.state = 'applied'
            AND coalesce(o.plan_code,'') = '' AND o.amount_kopecks = e.amount_kop
            AND o.tokens = e.paid_tokens::bigint + e.bonus_tokens FOR SHARE;
    ELSE
        SELECT o.user_id INTO STRICT matched FROM public.yookassa_payment_intents o
            WHERE o.payment_id::text = e.payment_id::text AND o.state = 'applied'
            AND o.provider_status = 'succeeded' AND o.payment_type = 'topup'
            AND coalesce(o.plan_code,'') = '' AND o.amount_rub * 100 = e.amount_kop
            AND o.tokens = e.paid_tokens::bigint + e.bonus_tokens FOR SHARE;
    END IF;
    IF matched IS DISTINCT FROM e.referred_id THEN
        RAISE EXCEPTION 'Buyer mismatch';
    END IF;
    INSERT INTO partner_rewards_private.approved
        (commission_id,provider,payment_id,account_id,buyer_id,net_paid_tokens)
        VALUES (cid,e.provider,e.payment_id,e.account_id,e.buyer_id,e.paid_tokens);
    RETURN partner_rewards_private.credit(cid);
END $$;
REVOKE ALL ON FUNCTION partner_rewards_private.credit_verified(uuid) FROM PUBLIC;

-- Trusted backend writer. The service-role key is held only by the server;
-- browser roles cannot insert or refresh provider evidence directly.
CREATE FUNCTION partner_rewards_private.record_provider_refund_evidence(
    p_provider text,
    p_payment_id text,
    p_provider_status text,
    p_currency text,
    p_gross_amount_kop bigint,
    p_refunded_amount_kop bigint,
    p_verified_at timestamptz,
    p_provider_updated_at timestamptz DEFAULT NULL,
    p_refund_detected boolean DEFAULT NULL
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog AS $$
DECLARE
    v_refund_detected boolean := coalesce(p_refund_detected, false)
        OR p_refunded_amount_kop > 0 OR upper(btrim(coalesce(p_provider_status,''))) IN
            ('PARTIAL_REFUNDED','PARTIAL_REVERSED','REFUNDED','REVERSED');
BEGIN
    IF p_provider NOT IN ('tbank','yookassa')
       OR btrim(coalesce(p_payment_id,'')) = ''
       OR btrim(coalesce(p_provider_status,'')) = ''
       OR p_currency <> 'RUB'
       OR p_gross_amount_kop <= 0
       OR p_refunded_amount_kop < 0
       OR p_refunded_amount_kop > p_gross_amount_kop
       OR p_verified_at IS NULL
       OR p_verified_at < now() - interval '30 seconds'
       OR p_verified_at > now() + interval '30 seconds' THEN
        RAISE EXCEPTION 'Invalid provider refund evidence';
    END IF;

    INSERT INTO partner_rewards_private.provider_refund_evidence AS current_evidence
        (provider,payment_id,provider_status,currency,gross_amount_kop,
         refunded_amount_kop,refund_detected,verified_at,provider_updated_at)
    VALUES
        (p_provider,p_payment_id,p_provider_status,p_currency,p_gross_amount_kop,
         p_refunded_amount_kop,v_refund_detected,p_verified_at,p_provider_updated_at)
    ON CONFLICT (provider,payment_id) DO UPDATE SET
        -- Refund observations are monotonic: a late/stale clean response must
        -- never erase a previously observed partial or full refund.
        provider_status = CASE
            WHEN current_evidence.refund_detected AND NOT EXCLUDED.refund_detected
            THEN current_evidence.provider_status ELSE EXCLUDED.provider_status END,
        refunded_amount_kop = GREATEST(current_evidence.refunded_amount_kop,
                                        EXCLUDED.refunded_amount_kop),
        refund_detected = current_evidence.refund_detected OR EXCLUDED.refund_detected,
        verified_at = EXCLUDED.verified_at,
        provider_updated_at = CASE
            WHEN EXCLUDED.provider_updated_at IS NULL THEN current_evidence.provider_updated_at
            WHEN current_evidence.provider_updated_at IS NULL THEN EXCLUDED.provider_updated_at
            ELSE GREATEST(current_evidence.provider_updated_at,EXCLUDED.provider_updated_at) END
    WHERE current_evidence.currency = EXCLUDED.currency
      AND current_evidence.gross_amount_kop = EXCLUDED.gross_amount_kop;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Provider evidence amount/currency conflicts with existing payment';
    END IF;
END $$;
REVOKE ALL ON FUNCTION partner_rewards_private.record_provider_refund_evidence(
    text,text,text,text,bigint,bigint,timestamptz,timestamptz,boolean
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION partner_rewards_private.record_provider_refund_evidence(
    text,text,text,text,bigint,bigint,timestamptz,timestamptz,boolean
) TO service_role;

-- PostgREST exposes the public schema; keep the private writer behind a
-- narrowly scoped SECURITY DEFINER bridge callable only by service_role.
CREATE FUNCTION public.nabex_record_provider_refund_evidence(
    p_provider text,
    p_payment_id text,
    p_provider_status text,
    p_currency text,
    p_gross_amount_kop bigint,
    p_refunded_amount_kop bigint,
    p_verified_at timestamptz,
    p_provider_updated_at timestamptz DEFAULT NULL,
    p_refund_detected boolean DEFAULT NULL
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM partner_rewards_private.record_provider_refund_evidence(
        p_provider,p_payment_id,p_provider_status,p_currency,p_gross_amount_kop,
        p_refunded_amount_kop,p_verified_at,p_provider_updated_at,p_refund_detected
    );
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_record_provider_refund_evidence(
    text,text,text,text,bigint,bigint,timestamptz,timestamptz,boolean
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_record_provider_refund_evidence(
    text,text,text,text,bigint,bigint,timestamptz,timestamptz,boolean
) TO service_role;
COMMIT;
