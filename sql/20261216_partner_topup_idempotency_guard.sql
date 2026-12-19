-- Safe idempotent wrapper for concurrent partner top-up retries.
-- Prepared for staging review; this file does not apply itself to any database.
BEGIN;

DO $preflight$
BEGIN
    IF to_regclass('public.partner_commissions') IS NULL THEN
        RAISE EXCEPTION 'partner top-up guard preflight failed: partner_commissions is missing';
    END IF;

    IF to_regprocedure('public.partner_apply_topup_commission(bigint,text,numeric,integer,text,jsonb)') IS NULL THEN
        RAISE EXCEPTION 'partner top-up guard preflight failed: existing commission RPC signature differs';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_constraint
         WHERE conrelid = 'public.partner_commissions'::regclass
           AND conname = 'partner_commissions_source_payment_id_key'
           AND contype = 'u'
    ) THEN
        RAISE EXCEPTION 'partner top-up guard preflight failed: source_payment_id unique constraint is missing';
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
             SELECT 1
               FROM information_schema.columns c
              WHERE c.table_schema = 'public'
                AND c.table_name = 'partner_commissions'
                AND c.column_name = required.column_name
         )
    ) THEN
        RAISE EXCEPTION 'partner top-up guard preflight failed: immutable payment identity columns are missing from partner_commissions';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'service_role') THEN
        RAISE EXCEPTION 'partner top-up guard preflight failed: service_role is missing';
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
    BEGIN
        v_result := public.partner_apply_topup_commission(
            p_referred_user_id,
            btrim(p_source_payment_id),
            p_payment_amount_rub,
            p_purchased_tokens,
            p_payment_provider,
            coalesce(p_meta, '{}'::jsonb)
        );

        -- The legacy RPC can return duplicate=true from its own pre-check
        -- without raising unique_violation. Validate that path too.
        IF coalesce((v_result->>'duplicate')::boolean, false) THEN
            SELECT id, partner_user_id, referred_user_id, payment_provider,
                   payment_amount_rub, purchased_tokens, commission_amount_rub
              INTO v_existing
              FROM public.partner_commissions
             WHERE source_payment_id = btrim(p_source_payment_id)
             LIMIT 1;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'duplicate commission result has no persisted payment row';
            END IF;

            IF v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
               OR v_existing.payment_provider IS DISTINCT FROM p_payment_provider
               OR v_existing.payment_amount_rub IS DISTINCT FROM p_payment_amount_rub
               OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens THEN
                RETURN jsonb_build_object(
                    'ok', false,
                    'duplicate', false,
                    'reason', 'payment_identity_payload_conflict'
                );
            END IF;
        END IF;
    EXCEPTION WHEN unique_violation THEN
        GET STACKED DIAGNOSTICS v_constraint_name = CONSTRAINT_NAME;

        IF v_constraint_name IS DISTINCT FROM 'partner_commissions_source_payment_id_key' THEN
            RAISE;
        END IF;

        SELECT id, partner_user_id, referred_user_id, payment_provider,
               payment_amount_rub, purchased_tokens, commission_amount_rub
          INTO v_existing
          FROM public.partner_commissions
         WHERE source_payment_id = btrim(p_source_payment_id)
         LIMIT 1;

        IF NOT FOUND THEN
            RAISE;
        END IF;

        -- A globally unique payment ID is not sufficient proof that a retry
        -- has the same immutable financial payload. Fail closed on any mismatch.
        IF v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
           OR v_existing.payment_provider IS DISTINCT FROM p_payment_provider
           OR v_existing.payment_amount_rub IS DISTINCT FROM p_payment_amount_rub
           OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens THEN
            RETURN jsonb_build_object(
                'ok', false,
                'duplicate', false,
                'reason', 'payment_identity_payload_conflict'
            );
        END IF;

        RETURN jsonb_build_object(
            'ok', true,
            'duplicate', true,
            'commission_id', v_existing.id,
            'partner_user_id', v_existing.partner_user_id,
            'commission_amount_rub', v_existing.commission_amount_rub
        );
    END;

    RETURN v_result;
END;
$function$;

REVOKE ALL ON FUNCTION public.partner_apply_topup_commission_guarded(bigint,text,numeric,integer,text,jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.partner_apply_topup_commission_guarded(bigint,text,numeric,integer,text,jsonb)
    TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
