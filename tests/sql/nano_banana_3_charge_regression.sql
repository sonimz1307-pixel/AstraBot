-- Only for disposable PostgreSQL with synthetic ledger and balance tables.
BEGIN;
DO $test$
DECLARE
    uid bigint := 860173;
    ref uuid := gen_random_uuid();
    debit uuid := gen_random_uuid();
    metadata jsonb := jsonb_build_object(
        'provider','kie','model','nano-banana-3','resolution','4K',
        'origin','workspace_image','request_fingerprint',repeat('a',64));
    result jsonb;
    reason_code text;
    marker text;
BEGIN
    INSERT INTO public.bot_user_balance VALUES (uid,100,now());
    FOR i IN 1..8 LOOP
        result := public.nabex_wan3_charge_once(uid,10,'nano_banana_3',ref,metadata,debit);
        ASSERT (result->>'charged')::boolean = (i = 1);
        ASSERT (result->>'already_charged')::boolean = (i > 1);
        ASSERT (result->>'balance_tokens')::int = 90;
    END LOOP;
    BEGIN
        PERFORM public.nabex_wan3_charge_once(uid,10,'nano_banana_3',ref,
            metadata || '{"resolution":"8K"}'::jsonb,gen_random_uuid());
        RAISE EXCEPTION 'Conflicting resolution accepted';
    EXCEPTION WHEN unique_violation THEN
        ASSERT SQLERRM = 'WAN3_IDEMPOTENCY_CONFLICT';
    END;
    BEGIN
        PERFORM public.nabex_wan3_charge_once(uid,200,'nano_banana_3',gen_random_uuid(),metadata,gen_random_uuid());
        RAISE EXCEPTION 'Overdraft accepted';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE 'WAN3_INSUFFICIENT_BALANCE:%';
    END;
    BEGIN
        PERFORM public.nabex_wan3_charge_once(uid,10,'nano_banana_3',gen_random_uuid(),metadata,debit);
        RAISE EXCEPTION 'Duplicate ledger id accepted';
    EXCEPTION WHEN unique_violation THEN
        ASSERT SQLERRM LIKE 'duplicate key%';
    END;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid) = 90;
    FOR i IN 1..8 LOOP
        ASSERT public.nabex_seedance25_refund_once(uid,10,'nano_banana_3_refund',ref,metadata,gen_random_uuid()) = (i=1);
    END LOOP;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid) = 100;
    ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=ref) = 2;
    FOREACH reason_code IN ARRAY ARRAY['wan3_video','seedance25_video'] LOOP
        ref := gen_random_uuid();
        marker := split_part(reason_code,'_',1) || '_recovery_open';
        result := public.nabex_wan3_charge_once(uid,10,reason_code,ref,'{}',gen_random_uuid());
        ASSERT (result->>'charged')::boolean;
        ASSERT (SELECT (meta->>marker)::boolean FROM public.bot_balance_ledger WHERE ref_id=ref);
        result := public.nabex_wan3_charge_once(uid,10,reason_code,ref,'{}',gen_random_uuid());
        ASSERT (result->>'already_charged')::boolean;
    END LOOP;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid) = 80;
END;
$test$;
ROLLBACK;
