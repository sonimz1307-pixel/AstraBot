-- REVIEW CANDIDATE. Execute only against disposable PostgreSQL in CI.
-- Not an approved staging or production migration.
-- Requires a transaction supplied by the caller (CI uses psql --single-transaction).
-- Preserve existing signature, owner and ACL; reject unreviewed definitions.
DO $guard$
DECLARE
    rpc regprocedure := 'public.nabex_seedance25_refund_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure;
    old_body text := $old$
declare
    v_lock_key bigint;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'invalid telegram_user_id';
    end if;
    if p_amount is null or p_amount <= 0 then
        raise exception 'refund amount must be positive';
    end if;
    if p_reason is null or btrim(p_reason) = '' then
        raise exception 'refund reason is required';
    end if;
    if p_ref_id is null then
        raise exception 'refund ref_id is required';
    end if;
    if p_ledger_id is null then
        raise exception 'ledger id is required';
    end if;

    -- Serialize concurrent retries of the same refund without changing the
    -- schema or adding a global unique index that could affect other generators.
    v_lock_key := hashtextextended(
        p_telegram_user_id::text || ':' || p_reason || ':' || p_ref_id::text,
        0
    );
    perform pg_advisory_xact_lock(v_lock_key);

    if exists (
        select 1
        from public.bot_balance_ledger
        where reason = p_reason
          and ref_id = p_ref_id
        limit 1
    ) then
        return false;
    end if;

    insert into public.bot_user_balance (telegram_user_id, balance_tokens, updated_at)
    values (p_telegram_user_id, p_amount, now())
    on conflict (telegram_user_id) do update
    set balance_tokens = coalesce(public.bot_user_balance.balance_tokens, 0) + excluded.balance_tokens,
        updated_at = now();

    insert into public.bot_balance_ledger (
        id,
        telegram_user_id,
        delta_tokens,
        reason,
        ref_id,
        meta
    ) values (
        p_ledger_id,
        p_telegram_user_id,
        p_amount,
        p_reason,
        p_ref_id,
        coalesce(p_meta, '{}'::jsonb)
    );

    return true;
end;
$old$;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_proc p WHERE p.oid = rpc
        AND p.prosecdef AND p.prorettype = 'boolean'::regtype
        AND p.proconfig = ARRAY['search_path=public']
        AND btrim(replace(p.prosrc, chr(13), ''), E'\n\t ') =
            btrim(replace(old_body, chr(13), ''), E'\n\t ')
    ) THEN
        RAISE EXCEPTION 'REFUND_CANDIDATE_BASELINE_MISMATCH';
    END IF;
    IF has_function_privilege('anon', rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'REFUND_CANDIDATE_ACL_MISMATCH';
    END IF;
END;
$guard$;

CREATE OR REPLACE FUNCTION public.nabex_seedance25_refund_once(
    p_telegram_user_id bigint, p_amount integer, p_reason text,
    p_ref_id uuid, p_meta jsonb, p_ledger_id uuid
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_charge_reason text;
    v_source record;
    v_credit record;
    v_count integer := 0;
    v_credits integer := 0;
    v_key text;
    v_meta jsonb := coalesce(p_meta, '{}'::jsonb);
BEGIN
    IF p_telegram_user_id IS NULL OR p_telegram_user_id <= 0
       OR p_amount IS NULL OR p_amount <= 0
       OR p_ref_id IS NULL OR p_ledger_id IS NULL
       OR jsonb_typeof(v_meta) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'REFUND_INVALID_ARGUMENTS' USING ERRCODE = '22023';
    END IF;
    v_charge_reason := CASE p_reason
        WHEN 'seedance25_video_refund' THEN 'seedance25_video'
        WHEN 'wan3_video_refund' THEN 'wan3_video'
        WHEN 'happywan_video_refund' THEN 'happywan_video'
        WHEN 'nano_banana_3_refund' THEN 'nano_banana_3'
        WHEN 'gpt_image_26_flare_refund' THEN 'gpt_image_26_flare'
        WHEN 'gpt_image_26_sunburst_refund' THEN 'gpt_image_26_sunburst'
        WHEN 'kling3_kie_refund' THEN 'kling3_kie_create'
        WHEN 'kling3_turbo_refund' THEN 'kling3_turbo_create'
        WHEN 'workspace_topaz_photo_refund' THEN 'workspace_topaz_photo'
        ELSE NULL END;
    IF v_charge_reason IS NULL THEN
        RAISE EXCEPTION 'REFUND_UNSUPPORTED_REASON' USING ERRCODE = '22023';
    END IF;

    -- Share the ref lock with the existing atomic video/HappyWan/NB3 charge.
    -- Retain the original refund lock namespace as an additional boundary.
    PERFORM pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));
    PERFORM pg_advisory_xact_lock(hashtextextended(
        p_telegram_user_id::text || ':' || p_reason || ':' || p_ref_id::text, 0));

    -- Inspect all supported source reasons for this reference, not just
    -- the requested user; conflicting historical rows require review.
    FOR v_source IN
        SELECT telegram_user_id, delta_tokens, reason, meta
        FROM public.bot_balance_ledger
        WHERE ref_id = p_ref_id AND reason IN (
            'seedance25_video','wan3_video','happywan_video','nano_banana_3',
            'gpt_image_26_flare','gpt_image_26_sunburst','kling3_kie_create','kling3_turbo_create','workspace_topaz_photo'
        ) FOR UPDATE
    LOOP
        v_count := v_count + 1;
        IF v_count <> 1
           OR v_source.telegram_user_id IS DISTINCT FROM p_telegram_user_id
           OR v_source.reason IS DISTINCT FROM v_charge_reason
           OR v_source.delta_tokens IS DISTINCT FROM -p_amount
           OR jsonb_typeof(v_source.meta) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'REFUND_SOURCE_CONFLICT' USING ERRCODE = '22023';
        END IF;
        FOREACH v_key IN ARRAY ARRAY['provider','provider_kind','model','resolution','request_fingerprint'] LOOP
            IF v_meta ? v_key AND v_source.meta ? v_key
               AND (v_meta -> v_key) IS DISTINCT FROM (v_source.meta -> v_key) THEN
                RAISE EXCEPTION 'REFUND_SOURCE_METADATA_CONFLICT' USING ERRCODE = '22023';
            END IF;
        END LOOP;
    END LOOP;
    IF v_count <> 1 THEN
        RAISE EXCEPTION 'REFUND_SOURCE_MISSING' USING ERRCODE = '22023';
    END IF;

    -- A historical generic refund or another model credit on the same ref
    -- is not proof of this refund. Reject rather than mint a second credit.
    FOR v_credit IN
        SELECT telegram_user_id, delta_tokens, reason, meta
        FROM public.bot_balance_ledger
        WHERE ref_id = p_ref_id AND reason IN (
            'seedance25_video_refund','wan3_video_refund','happywan_video_refund',
            'nano_banana_3_refund','gpt_image_26_flare_refund',
            'gpt_image_26_sunburst_refund','kling3_kie_refund','kling3_turbo_refund',
            'workspace_topaz_photo_refund','workspace_video_refund'
        ) FOR UPDATE
    LOOP
        v_credits := v_credits + 1;
        IF v_credits <> 1
           OR v_credit.telegram_user_id IS DISTINCT FROM p_telegram_user_id
           OR v_credit.reason IS DISTINCT FROM p_reason
           OR v_credit.delta_tokens IS DISTINCT FROM p_amount
           OR jsonb_typeof(v_credit.meta) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'REFUND_EXISTING_CREDIT_CONFLICT' USING ERRCODE = '23505';
        END IF;
        FOREACH v_key IN ARRAY ARRAY['provider','provider_kind','model','resolution','request_fingerprint'] LOOP
            IF v_meta ? v_key AND v_credit.meta ? v_key
               AND (v_meta -> v_key) IS DISTINCT FROM (v_credit.meta -> v_key) THEN
                RAISE EXCEPTION 'REFUND_CREDIT_METADATA_CONFLICT' USING ERRCODE = '23505';
            END IF;
        END LOOP;
    END LOOP;
    IF v_credits = 1 THEN RETURN false; END IF;

    -- Never create a balance for an absent account on refund.
    UPDATE public.bot_user_balance
    SET balance_tokens = balance_tokens + p_amount, updated_at = now()
    WHERE telegram_user_id = p_telegram_user_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'REFUND_BALANCE_MISSING' USING ERRCODE = '22023';
    END IF;
    INSERT INTO public.bot_balance_ledger(id, telegram_user_id, delta_tokens, reason, ref_id, meta)
    VALUES(p_ledger_id, p_telegram_user_id, p_amount, p_reason, p_ref_id, v_meta);
    RETURN true;
END;
$function$;

DO $guard$
DECLARE
    rpc regprocedure := 'public.nabex_seedance25_refund_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure;
BEGIN
    IF has_function_privilege('anon', rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'REFUND_CANDIDATE_ACL_CHANGED';
    END IF;
END;
$guard$;
