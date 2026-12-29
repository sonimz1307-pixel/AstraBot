-- Offline candidate only. No public RPC, automatic import or production rollout.
-- Only a trusted reconciler may stage settled, eligible purchases. Never round
-- partially paid historical rewards into this queue. They need separate review.
BEGIN;
CREATE SCHEMA partner_rewards_private;
REVOKE ALL ON SCHEMA partner_rewards_private FROM PUBLIC;

CREATE TABLE partner_rewards_private.approved (
    commission_id uuid PRIMARY KEY,
    provider text NOT NULL CHECK (provider IN ('tbank','yookassa')),
    payment_id text NOT NULL CHECK (btrim(payment_id) <> ''), -- provider-native ID: numeric T-Bank PaymentId or YooKassa UUID
    account_id bigint NOT NULL CHECK (account_id > 0),
    buyer_id bigint NOT NULL CHECK (buyer_id > 0 AND buyer_id <> account_id),
    net_paid_tokens bigint NOT NULL CHECK (net_paid_tokens BETWEEN 1 AND 2147483647),
    approved_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, payment_id)
);
CREATE TABLE partner_rewards_private.carry (
    account_id bigint PRIMARY KEY,
    tenths smallint NOT NULL DEFAULT 0 CHECK (tenths BETWEEN 0 AND 9)
);
CREATE TABLE partner_rewards_private.receipts (
    commission_id uuid PRIMARY KEY REFERENCES partner_rewards_private.approved,
    credited integer NOT NULL CHECK (credited >= 0),
    ledger_id uuid UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((credited = 0) = (ledger_id IS NULL))
);
REVOKE ALL ON ALL TABLES IN SCHEMA partner_rewards_private FROM PUBLIC;

CREATE FUNCTION partner_rewards_private.credit(request_id uuid)
RETURNS partner_rewards_private.receipts
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE
    src partner_rewards_private.approved;
    receipt partner_rewards_private.receipts;
    total bigint;
    result jsonb;
BEGIN
    SELECT * INTO STRICT src FROM partner_rewards_private.approved
        WHERE commission_id = request_id FOR UPDATE;
    SELECT * INTO receipt FROM partner_rewards_private.receipts
        WHERE commission_id = request_id;
    IF FOUND THEN RETURN receipt; END IF;

    INSERT INTO partner_rewards_private.carry(account_id) VALUES (src.account_id)
        ON CONFLICT DO NOTHING;
    SELECT tenths + src.net_paid_tokens INTO STRICT total
        FROM partner_rewards_private.carry WHERE account_id = src.account_id FOR UPDATE;
    UPDATE partner_rewards_private.carry SET tenths = total % 10 WHERE account_id = src.account_id;
    receipt.credited := total / 10;
    IF receipt.credited > 0 THEN
        receipt.ledger_id := gen_random_uuid();
        SELECT public.nabex_balance_change(
            p_user_id => src.account_id, p_delta => receipt.credited,
            p_reason => 'partner_token_reward', p_ref_id => request_id,
            p_meta => jsonb_build_object('provider', src.provider, 'payment_id', src.payment_id),
            p_ledger_id => receipt.ledger_id
        ) INTO result;
        IF result->'ok' IS DISTINCT FROM 'true'::jsonb
            OR result->>'ledger_id' IS DISTINCT FROM receipt.ledger_id::text
            OR NOT EXISTS (SELECT 1 FROM public.bot_balance_ledger
                WHERE id = receipt.ledger_id AND telegram_user_id = src.account_id
                AND delta_tokens = receipt.credited AND ref_id = request_id
                AND reason = 'partner_token_reward') THEN
            RAISE EXCEPTION 'Partner ledger confirmation missing';
        END IF;
    END IF;
    INSERT INTO partner_rewards_private.receipts(commission_id, credited, ledger_id)
        VALUES (request_id, receipt.credited, receipt.ledger_id) RETURNING * INTO receipt;
    RETURN receipt;
END;
$$;
REVOKE ALL ON FUNCTION partner_rewards_private.credit(uuid) FROM PUBLIC;
COMMIT;
