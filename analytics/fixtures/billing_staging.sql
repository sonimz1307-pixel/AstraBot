-- Synthetic billing contract. Apply only to an empty, isolated staging database.
BEGIN;

DO $$
BEGIN
    IF current_database() <> 'nabex_billing_staging' THEN
        RAISE EXCEPTION 'Use the dedicated synthetic billing database';
    END IF;
END;
$$;

CREATE SCHEMA billing_stage;
CREATE EXTENSION "uuid-ossp" WITH SCHEMA billing_stage;

CREATE TABLE public.workspace_accounts (
    id bigint PRIMARY KEY,
    telegram_user_id bigint UNIQUE
);

CREATE TABLE public.bot_user_balance (
    telegram_user_id bigint PRIMARY KEY,
    balance_tokens integer NOT NULL CHECK (balance_tokens >= 0)
);

CREATE TABLE public.bot_balance_ledger (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telegram_user_id bigint NOT NULL REFERENCES public.bot_user_balance,
    delta_tokens integer NOT NULL CHECK (delta_tokens <> 0),
    reason text NOT NULL,
    ref_id text NOT NULL,
    created_at timestamptz NOT NULL,
    meta jsonb NOT NULL DEFAULT '{}'
);

CREATE INDEX ON public.bot_balance_ledger (ref_id);
CREATE UNIQUE INDEX ON public.bot_balance_ledger (ref_id, reason)
    WHERE reason IN ('balance_merge_debit', 'balance_merge_credit');
CREATE UNIQUE INDEX ON public.bot_balance_ledger (ref_id, reason)
    WHERE reason IN ('suno_refund', 'workspace_music_refund');

CREATE TABLE public.yookassa_payment_intents (
    payment_id text PRIMARY KEY,
    user_id bigint NOT NULL,
    tokens integer NOT NULL,
    amount_rub numeric NOT NULL,
    state text NOT NULL,
    provider_status text NOT NULL,
    payment_type text NOT NULL
);

CREATE TABLE public.yookassa_refunds (payment_id text NOT NULL, status text NOT NULL);

CREATE TABLE billing_stage.balance_merges (
    ref_id uuid PRIMARY KEY,
    source_user_id bigint NOT NULL,
    target_user_id bigint NOT NULL,
    tokens integer NOT NULL CHECK (tokens > 0),
    transferred_at timestamptz NOT NULL,
    UNIQUE (source_user_id, target_user_id)
);

CREATE FUNCTION public.nabex_balance_merge(p_source bigint, p_target bigint, p_ref_id uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
DECLARE
    available integer;
    merged_at timestamptz;
BEGIN
    IF p_source IS NULL OR p_target IS NULL OR p_source <= 0 OR p_target <= 0 OR p_ref_id IS NULL THEN
        RAISE EXCEPTION 'A merge requires two positive IDs and a reference';
    END IF;
    IF p_source = p_target THEN
        RETURN jsonb_build_object('ok', true, 'merged', false, 'reason', 'same_user_id');
    END IF;
    IF p_ref_id <> billing_stage.uuid_generate_v5(
        billing_stage.uuid_ns_url(), format('astrabot:balance-merge:%s->%s', p_source, p_target)
    ) THEN
        RAISE EXCEPTION 'Invalid balance merge reference';
    END IF;
    PERFORM 1 FROM public.workspace_accounts
     WHERE id = p_target AND telegram_user_id = p_source
       AND NOT EXISTS (SELECT 1 FROM public.workspace_accounts WHERE id = p_source)
     FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Balance merge requires an unambiguous Telegram to Workspace link';
    END IF;

    INSERT INTO public.bot_user_balance (telegram_user_id, balance_tokens)
        SELECT owner_id, 0 FROM unnest(ARRAY[p_source, p_target]) AS owners(owner_id) ORDER BY owner_id
        ON CONFLICT (telegram_user_id) DO NOTHING;
    PERFORM 1 FROM public.bot_user_balance
     WHERE telegram_user_id IN (p_source, p_target) ORDER BY telegram_user_id FOR UPDATE;

    IF EXISTS (SELECT 1 FROM billing_stage.balance_merges WHERE ref_id = p_ref_id) THEN
        RETURN jsonb_build_object('ok', true, 'merged', false, 'reason', 'already_applied');
    END IF;
    SELECT balance_tokens INTO STRICT available FROM public.bot_user_balance WHERE telegram_user_id = p_source;
    IF available = 0 THEN
        RETURN jsonb_build_object('ok', true, 'merged', false, 'reason', 'empty_source');
    END IF;

    merged_at := clock_timestamp();
    UPDATE public.bot_user_balance SET balance_tokens = 0 WHERE telegram_user_id = p_source;
    UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + available WHERE telegram_user_id = p_target;
    INSERT INTO billing_stage.balance_merges VALUES (p_ref_id, p_source, p_target, available, merged_at);
    INSERT INTO public.bot_balance_ledger (telegram_user_id, delta_tokens, reason, ref_id, created_at)
    VALUES (p_source, -available, 'balance_merge_debit', p_ref_id::text, merged_at),
           (p_target, available, 'balance_merge_credit', p_ref_id::text, merged_at);
    RETURN jsonb_build_object('ok', true, 'merged', true, 'tokens', available);
END;
$$;

REVOKE EXECUTE ON FUNCTION public.nabex_balance_merge(bigint, bigint, uuid) FROM PUBLIC;

CREATE FUNCTION billing_stage.confirm_cross_balance_refund(p_event_id text, p_charge_ref text)
RETURNS text
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $$
DECLARE
    refund_id bigint;
    original_ref text;
BEGIN
    IF NULLIF(btrim(p_event_id), '') IS NULL OR NULLIF(btrim(p_charge_ref), '') IS NULL THEN
        RAISE EXCEPTION 'A confirmation requires a refund event and charge reference';
    END IF;
    SELECT id, meta->>'refund_charge_ref' INTO STRICT refund_id, original_ref
      FROM public.bot_balance_ledger
     WHERE ref_id = p_event_id AND reason = 'suno_refund'
     FOR UPDATE;
    IF original_ref IS NULL THEN
        UPDATE public.bot_balance_ledger
           SET meta = meta || jsonb_build_object('refund_event_id', p_event_id, 'refund_charge_ref', p_charge_ref)
         WHERE id = refund_id;
        RETURN 'confirmed';
    END IF;
    IF original_ref = p_charge_ref THEN
        RETURN 'already_confirmed';
    END IF;
    UPDATE public.bot_balance_ledger
       SET meta = meta || '{"refund_confirmation_conflict":true}'::jsonb
     WHERE id = refund_id;
    RETURN 'conflict';
END;
$$;

REVOKE EXECUTE ON FUNCTION billing_stage.confirm_cross_balance_refund(text, text) FROM PUBLIC;
CREATE ROLE billing_stage_reader NOLOGIN;
GRANT USAGE ON SCHEMA billing_stage TO billing_stage_reader;
GRANT SELECT ON public.workspace_accounts, public.bot_user_balance, public.bot_balance_ledger,
    public.yookassa_payment_intents, public.yookassa_refunds, billing_stage.balance_merges TO billing_stage_reader;

COMMIT;
