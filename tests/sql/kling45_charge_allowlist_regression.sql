-- Disposable CI fixture only. Run after KLING45_CHARGE_ALLOWLIST_CANDIDATE.sql.
SET plpgsql.check_asserts = on;
DO $test$
DECLARE
    uid bigint := 860381;
    other_uid bigint := 860382;
    rid uuid := '00000000-0000-0000-0000-000000000381';
    happy_ref uuid := gen_random_uuid();
    happy_meta jsonb := jsonb_build_object('provider','kie','model','happywan/video',
        'origin','workspace_video','resolution','480P','request_fingerprint',repeat('a',64));
    result jsonb;
BEGIN
    INSERT INTO public.bot_user_balance(telegram_user_id,balance_tokens,updated_at)
    VALUES(uid,100,now()),(other_uid,100,now());

    result := public.nabex_wan3_charge_once(
        uid,20,'kling45_video',rid,
        '{"provider_kind":"kling45","origin":"telegram_kling45"}'::jsonb,
        gen_random_uuid()
    );
    ASSERT result->>'ok' = 'true';
    ASSERT result->>'charged' = 'true';
    ASSERT result->>'already_charged' = 'false';
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=80;
    ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=rid AND reason='kling45_video')=1;
    ASSERT (SELECT meta->>'kling45_atomic_charge_v1' FROM public.bot_balance_ledger WHERE ref_id=rid)='true';

    result := public.nabex_wan3_charge_once(
        uid,20,'kling45_video',rid,
        '{"provider_kind":"kling45","origin":"telegram_kling45"}'::jsonb,
        gen_random_uuid()
    );
    ASSERT result->>'ok' = 'true';
    ASSERT result->>'charged' = 'false';
    ASSERT result->>'already_charged' = 'true';
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=80;
    ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=rid AND reason='kling45_video')=1;

    BEGIN
        PERFORM public.nabex_wan3_charge_once(
            uid,20,'kling45_video',gen_random_uuid(),'{}'::jsonb,gen_random_uuid()
        );
        RAISE EXCEPTION 'missing Kling 4.5 provider metadata accepted';
    EXCEPTION WHEN invalid_parameter_value THEN
        ASSERT SQLERRM='KLING45_INVALID_METADATA';
    END;

    BEGIN
        PERFORM public.nabex_wan3_charge_once(
            other_uid,20,'kling45_video',rid,
            '{"provider_kind":"kling45"}'::jsonb,gen_random_uuid()
        );
        RAISE EXCEPTION 'cross-user ref reuse accepted';
    EXCEPTION WHEN unique_violation THEN
        ASSERT SQLERRM='WAN3_IDEMPOTENCY_CONFLICT';
    END;

    BEGIN
        PERFORM public.nabex_wan3_charge_once(
            uid,21,'kling45_video',rid,
            '{"provider_kind":"kling45"}'::jsonb,gen_random_uuid()
        );
        RAISE EXCEPTION 'amount mismatch ref reuse accepted';
    EXCEPTION WHEN unique_violation THEN
        ASSERT SQLERRM='WAN3_IDEMPOTENCY_CONFLICT';
    END;

    UPDATE public.bot_user_balance SET balance_tokens=5 WHERE telegram_user_id=other_uid;
    BEGIN
        PERFORM public.nabex_wan3_charge_once(
            other_uid,10,'kling45_video',gen_random_uuid(),
            '{"provider_kind":"kling45"}'::jsonb,gen_random_uuid()
        );
        RAISE EXCEPTION 'insufficient Kling 4.5 balance accepted';
    EXCEPTION WHEN raise_exception THEN
        ASSERT SQLERRM LIKE 'KLING45_INSUFFICIENT_BALANCE:5:10';
    END;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=other_uid)=5;
    result := public.nabex_wan3_charge_once(uid,10,'happywan_video',happy_ref,happy_meta,gen_random_uuid());
    ASSERT result->>'charged' = 'true';
    result := public.nabex_wan3_charge_once(uid,10,'happywan_video',happy_ref,happy_meta,gen_random_uuid());
    ASSERT result->>'already_charged' = 'true';
    ASSERT (SELECT meta->>'happywan_atomic_charge_v1' FROM public.bot_balance_ledger WHERE ref_id=happy_ref)='true';
    BEGIN
        PERFORM public.nabex_wan3_charge_once(uid,10,'happywan_video',happy_ref,
            happy_meta || jsonb_build_object('resolution','720P'),gen_random_uuid());
        RAISE EXCEPTION 'HappyWan replay with changed resolution accepted';
    EXCEPTION WHEN unique_violation THEN
        ASSERT SQLERRM='WAN3_IDEMPOTENCY_CONFLICT';
    END;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=70;
    RAISE NOTICE 'KLING45 CHARGE CANDIDATE: atomic debit, idempotency, metadata and balance guards passed';
END;
$test$;
