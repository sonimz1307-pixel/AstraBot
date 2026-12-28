BEGIN;

CREATE OR REPLACE FUNCTION public.nabex_magi2_workspace_settle(
    p_user_id bigint, p_ref_id uuid, p_amount integer,
    p_action text, p_fingerprint text, p_ledger_id uuid
) RETURNS text
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp
AS $function$
DECLARE
    v_source public.bot_balance_ledger%ROWTYPE;
    v_refund public.bot_balance_ledger%ROWTYPE;
    v_balance bigint;
    v_delta integer;
    v_reason text;
BEGIN
    IF p_user_id IS NULL OR p_user_id <= 0 OR p_ref_id IS NULL OR p_ledger_id IS NULL
       OR p_amount IS NULL OR p_amount NOT BETWEEN 12 AND 90 OR p_amount % 3 <> 0
       OR p_action IS NULL OR p_action NOT IN ('charge', 'refund')
       OR coalesce(p_fingerprint, '') !~ '^[a-f0-9]{64}$' THEN
        RAISE EXCEPTION 'MAGI2_INVALID_BILLING_REQUEST' USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('nabex:magi2:' || p_ref_id::text, 0));
    SELECT * INTO v_source
    FROM public.bot_balance_ledger
    WHERE ref_id = p_ref_id AND reason = 'magi2_video';
    IF v_source.id IS NOT NULL AND (
        v_source.telegram_user_id IS DISTINCT FROM p_user_id
        OR v_source.delta_tokens IS DISTINCT FROM -p_amount
        OR v_source.meta->>'request_fingerprint' IS DISTINCT FROM p_fingerprint
    ) THEN
        RAISE EXCEPTION 'MAGI2_DEBIT_CONFLICT' USING ERRCODE = '23505';
    END IF;
    IF p_action = 'refund' AND v_source.id IS NULL THEN
        RAISE EXCEPTION 'MAGI2_SOURCE_DEBIT_MISSING' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_refund
    FROM public.bot_balance_ledger
    WHERE ref_id = p_ref_id AND reason = 'magi2_video_refund';
    IF v_refund.id IS NOT NULL THEN
        IF v_refund.telegram_user_id IS DISTINCT FROM p_user_id
           OR v_refund.delta_tokens IS DISTINCT FROM p_amount
           OR v_refund.meta->>'request_fingerprint' IS DISTINCT FROM p_fingerprint THEN
            RAISE EXCEPTION 'MAGI2_REFUND_CONFLICT' USING ERRCODE = '23505';
        END IF;
        RETURN 'already_refunded';
    END IF;
    IF p_action = 'charge' AND v_source.id IS NOT NULL THEN
        RETURN 'already_charged';
    END IF;

    SELECT balance_tokens INTO v_balance
    FROM public.bot_user_balance
    WHERE telegram_user_id = p_user_id
    FOR UPDATE;
    IF p_action = 'charge' THEN
        IF coalesce(v_balance, 0) < p_amount THEN RETURN 'insufficient_balance'; END IF;
        v_delta := -p_amount;
        v_reason := 'magi2_video';
    ELSE
        IF v_balance IS NULL THEN
            RAISE EXCEPTION 'MAGI2_BALANCE_MISSING' USING ERRCODE = '22023';
        END IF;
        v_delta := p_amount;
        v_reason := 'magi2_video_refund';
    END IF;
    UPDATE public.bot_user_balance
       SET balance_tokens = v_balance + v_delta, updated_at = now()
     WHERE telegram_user_id = p_user_id;
    INSERT INTO public.bot_balance_ledger
        (id, telegram_user_id, delta_tokens, reason, ref_id, meta)
    VALUES
        (p_ledger_id, p_user_id, v_delta, v_reason, p_ref_id,
         jsonb_build_object('origin', 'workspace_video', 'provider', 'toapis',
                            'model', 'magi-2', 'request_fingerprint', p_fingerprint));
    RETURN CASE WHEN p_action = 'charge' THEN 'charged' ELSE 'refunded' END;
END;
$function$;

REVOKE ALL ON FUNCTION public.nabex_magi2_workspace_settle(bigint, uuid, integer, text, text, uuid)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_magi2_workspace_settle(bigint, uuid, integer, text, text, uuid)
    TO service_role;

COMMIT;
