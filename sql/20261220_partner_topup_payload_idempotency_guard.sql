-- Harden partner commission retries: identical replay is idempotent;
-- reuse of a payment ID with different payment facts is a hard conflict.
-- Prepared for review only. This migration does not apply itself to any database.
BEGIN;

DO $preflight$
BEGIN
    IF to_regclass('public.partner_commissions') IS NULL THEN
        RAISE EXCEPTION 'partner replay guard preflight failed: partner_commissions is missing';
    END IF;
    IF to_regprocedure('public.partner_apply_topup_commission(bigint,text,numeric,integer,text,jsonb)') IS NULL THEN
        RAISE EXCEPTION 'partner replay guard preflight failed: commission RPC signature differs';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.partner_commissions'::regclass
          AND conname = 'partner_commissions_source_payment_id_key'
          AND contype = 'u'
    ) THEN
        RAISE EXCEPTION 'partner replay guard preflight failed: unique source payment constraint is missing';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'service_role') THEN
        RAISE EXCEPTION 'partner replay guard preflight failed: service_role is missing';
    END IF;
    IF EXISTS (
        SELECT required.column_name
        FROM (VALUES
            ('referred_user_id'),
            ('payment_provider'),
            ('payment_amount_rub'),
            ('purchased_tokens')
        ) AS required(column_name)
        WHERE NOT EXISTS (
            SELECT 1 FROM information_schema.columns c
            WHERE c.table_schema = 'public'
              AND c.table_name = 'partner_commissions'
              AND c.column_name = required.column_name
        )
    ) THEN
        RAISE EXCEPTION 'partner replay guard preflight failed: payment identity columns are missing';
    END IF;
END;
$preflight$;

CREATE OR REPLACE FUNCTION public.partner_apply_topup_commission_guarded(
    p_referred_user_id bigint,
    p_source_payment_id text,
    p_payment_amount_rub numeric,
    p_purchased_tokens integer,
    p_payment_provider text,
    p_meta jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $function$
DECLARE
    v_result jsonb;
    v_constraint_name text;
    v_existing record;
BEGIN
    IF p_source_payment_id IS NULL OR btrim(p_source_payment_id) = '' THEN
        RETURN public.partner_apply_topup_commission(
            p_referred_user_id, p_source_payment_id, p_payment_amount_rub,
            p_purchased_tokens, p_payment_provider, coalesce(p_meta, '{}'::jsonb)
        );
    END IF;

    -- Serialize guarded calls for the same payment. The unique constraint below
    -- remains the final backstop for legacy callers that bypass this wrapper.
    PERFORM pg_advisory_xact_lock(
        hashtextextended('partner-commission:' || btrim(p_source_payment_id), 0)
    );

    -- Fast replay path. Do not trust a payment ID alone: all immutable payment
    -- identity fields must match before the existing commission is returned.
    SELECT id, partner_user_id, referred_user_id, payment_provider,
           payment_amount_rub, purchased_tokens, commission_amount_rub
      INTO v_existing
      FROM public.partner_commissions
     WHERE source_payment_id = btrim(p_source_payment_id)
     LIMIT 1;

    IF FOUND THEN
        IF v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
           OR lower(btrim(coalesce(v_existing.payment_provider, '')))
                IS DISTINCT FROM lower(btrim(coalesce(p_payment_provider, '')))
           OR v_existing.payment_amount_rub IS DISTINCT FROM p_payment_amount_rub
           OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens
        THEN
            RAISE EXCEPTION 'Conflicting partner commission replay for source payment ID';
        END IF;

        RETURN jsonb_build_object(
            'ok', true,
            'duplicate', true,
            'commission_id', v_existing.id,
            'partner_user_id', v_existing.partner_user_id,
            'commission_amount_rub', v_existing.commission_amount_rub
        );
    END IF;

    BEGIN
        v_result := public.partner_apply_topup_commission(
            p_referred_user_id,
            btrim(p_source_payment_id),
            p_payment_amount_rub,
            p_purchased_tokens,
            p_payment_provider,
            coalesce(p_meta, '{}'::jsonb)
        );
    EXCEPTION WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS v_constraint_name = CONSTRAINT_NAME;
        IF v_constraint_name IS DISTINCT FROM 'partner_commissions_source_payment_id_key' THEN
            RAISE;
        END IF;

        -- Concurrent request won the unique insert. Re-read and validate the
        -- same immutable identity before classifying this call as a replay.
        SELECT id, partner_user_id, referred_user_id, payment_provider,
               payment_amount_rub, purchased_tokens, commission_amount_rub
          INTO v_existing
          FROM public.partner_commissions
         WHERE source_payment_id = btrim(p_source_payment_id)
         LIMIT 1;

        IF NOT FOUND THEN
            RAISE;
        END IF;

        IF v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
           OR lower(btrim(coalesce(v_existing.payment_provider, '')))
                IS DISTINCT FROM lower(btrim(coalesce(p_payment_provider, '')))
           OR v_existing.payment_amount_rub IS DISTINCT FROM p_payment_amount_rub
           OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens
        THEN
            RAISE EXCEPTION 'Conflicting concurrent partner commission replay for source payment ID';
        END IF;

        RETURN jsonb_build_object(
            'ok', true,
            'duplicate', true,
            'commission_id', v_existing.id,
            'partner_user_id', v_existing.partner_user_id,
            'commission_amount_rub', v_existing.commission_amount_rub
        );
    END;

    -- The legacy RPC can itself return duplicate=true after observing a row
    -- inserted by a caller that bypassed the guarded wrapper. Validate that
    -- replay too; never accept a payment-ID-only match.
    IF coalesce(v_result->>'duplicate', 'false') = 'true' THEN
        SELECT id, partner_user_id, referred_user_id, payment_provider,
               payment_amount_rub, purchased_tokens, commission_amount_rub
          INTO v_existing
          FROM public.partner_commissions
         WHERE source_payment_id = btrim(p_source_payment_id)
         LIMIT 1;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'Partner commission replay row disappeared';
        END IF;
        IF v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
           OR lower(btrim(coalesce(v_existing.payment_provider, '')))
                IS DISTINCT FROM lower(btrim(coalesce(p_payment_provider, '')))
           OR v_existing.payment_amount_rub IS DISTINCT FROM p_payment_amount_rub
           OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens
        THEN
            RAISE EXCEPTION 'Conflicting partner commission replay for source payment ID';
        END IF;

        RETURN jsonb_build_object(
            'ok', true,
            'duplicate', true,
            'commission_id', v_existing.id,
            'partner_user_id', v_existing.partner_user_id,
            'commission_amount_rub', v_existing.commission_amount_rub
        );
    END IF;

    RETURN v_result;
END;
$function$;

REVOKE ALL ON FUNCTION public.partner_apply_topup_commission_guarded(bigint,text,numeric,integer,text,jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.partner_apply_topup_commission_guarded(bigint,text,numeric,integer,text,jsonb)
    TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
