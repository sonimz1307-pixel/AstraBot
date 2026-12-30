-- Disposable fixture only. Run after the review candidate in the same CI transaction.
SET LOCAL plpgsql.check_asserts = on;
DO $test$
DECLARE
    uid bigint := 860371;
    other_uid bigint := 860372;
    rid uuid;
    reason_code text;
    expected_refund text;
    debit_id uuid;
    meta jsonb := '{"provider":"kie","model":"fixture"}';
    source_meta jsonb;
    kling_ref uuid;
    happywan_origin text;
    first_charge jsonb;
    repeated_charge jsonb;
BEGIN
    INSERT INTO public.bot_user_balance(telegram_user_id,balance_tokens,updated_at)
    VALUES(uid,100,now()),(other_uid,100,now());
    -- Use the actual candidate to debit, then refund twice against the same source.
    kling_ref := gen_random_uuid();
    source_meta := '{"provider_kind":"kling45","origin":"telegram_kling45"}'::jsonb;
    ASSERT (public.nabex_wan3_charge_once(uid,20,'kling45_video',kling_ref,source_meta,gen_random_uuid())->>'charged')::boolean;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=80;
    ASSERT public.nabex_seedance25_refund_once(uid,20,'kling45_video_refund',kling_ref,source_meta,gen_random_uuid());
    ASSERT NOT public.nabex_seedance25_refund_once(uid,20,'kling45_video_refund',kling_ref,source_meta,gen_random_uuid());
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=100;
    ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=kling_ref)=2;

    FOREACH happywan_origin IN ARRAY ARRAY['telegram_video', 'workspace_video'] LOOP
        rid := gen_random_uuid();
        source_meta := jsonb_build_object(
            'provider', 'kie', 'model', 'happywan/video', 'origin', happywan_origin,
            'resolution', '720P', 'request_fingerprint', repeat('a', 64)
        );
        first_charge := public.nabex_wan3_charge_once(
            uid,8,'happywan_video',rid,source_meta,gen_random_uuid());
        repeated_charge := public.nabex_wan3_charge_once(
            uid,8,'happywan_video',rid,source_meta,gen_random_uuid());
        ASSERT (first_charge->>'charged')::boolean;
        ASSERT (repeated_charge->>'already_charged')::boolean;
        ASSERT first_charge->>'ledger_id' = repeated_charge->>'ledger_id';
        ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=92;
        ASSERT public.nabex_seedance25_refund_once(
            uid,8,'happywan_video_refund',rid,source_meta,gen_random_uuid());
        ASSERT NOT public.nabex_seedance25_refund_once(
            uid,8,'happywan_video_refund',rid,source_meta,gen_random_uuid());
        ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=100;
        ASSERT (SELECT count(*) FROM public.bot_balance_ledger
                WHERE ref_id=rid AND reason='happywan_video' AND delta_tokens=-8)=1;
        ASSERT (SELECT count(*) FROM public.bot_balance_ledger
                WHERE ref_id=rid AND reason='happywan_video_refund' AND delta_tokens=8)=1;
        ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=rid)=2;
    END LOOP;

    FOREACH reason_code IN ARRAY ARRAY[
        'seedance25_video','wan3_video','happywan_video','nano_banana_3',
        'gpt_image_26_flare','gpt_image_26_sunburst','kling45_video'
    ] LOOP
        rid := gen_random_uuid();
        expected_refund := reason_code || '_refund';
        source_meta := meta;
        IF reason_code = 'kling45_video' THEN
            source_meta := source_meta || jsonb_build_object('provider_kind', 'kling45');
        END IF;
        UPDATE public.bot_user_balance SET balance_tokens=83 WHERE telegram_user_id=uid;
        INSERT INTO public.bot_balance_ledger(id,telegram_user_id,delta_tokens,reason,ref_id,meta)
        VALUES(gen_random_uuid(),uid,-17,reason_code,rid,source_meta);
        BEGIN
            PERFORM public.nabex_seedance25_refund_once(uid,18,expected_refund,rid,source_meta,gen_random_uuid());
            RAISE EXCEPTION 'wrong amount accepted';
        EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_CONFLICT'; END;
        BEGIN
            PERFORM public.nabex_seedance25_refund_once(other_uid,17,expected_refund,rid,source_meta,gen_random_uuid());
            RAISE EXCEPTION 'wrong user accepted';
        EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_CONFLICT'; END;
        BEGIN
            PERFORM public.nabex_seedance25_refund_once(uid,17,expected_refund,rid,source_meta || jsonb_build_object('model', 'different'),gen_random_uuid());
            RAISE EXCEPTION 'wrong metadata accepted';
        EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_METADATA_CONFLICT'; END;
        ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=83;
        ASSERT public.nabex_seedance25_refund_once(uid,17,expected_refund,rid,source_meta,gen_random_uuid());
        ASSERT NOT public.nabex_seedance25_refund_once(uid,17,expected_refund,rid,source_meta,gen_random_uuid());
        ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=100;
        ASSERT (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id=rid)=2;
    END LOOP;
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'seedance25_video_refund',gen_random_uuid(),meta,gen_random_uuid());
        RAISE EXCEPTION 'unbacked refund accepted';
    EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_MISSING'; END;
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'unknown',gen_random_uuid(),meta,gen_random_uuid());
        RAISE EXCEPTION 'unknown reason accepted';
    EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_UNSUPPORTED_REASON'; END;
    rid := gen_random_uuid();
    debit_id := gen_random_uuid();
    INSERT INTO public.bot_balance_ledger(id,telegram_user_id,delta_tokens,reason,ref_id,meta)
    VALUES(debit_id,uid,-17,'seedance25_video',rid,meta);
    UPDATE public.bot_user_balance SET balance_tokens=83 WHERE telegram_user_id=uid;
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'wan3_video_refund',rid,meta,gen_random_uuid());
        RAISE EXCEPTION 'cross model accepted';
    EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_CONFLICT'; END;
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'seedance25_video_refund',rid,meta,debit_id);
        RAISE EXCEPTION 'duplicate ledger id accepted';
    EXCEPTION WHEN unique_violation THEN ASSERT SQLERRM LIKE 'duplicate key%'; END;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=83;
    INSERT INTO public.bot_balance_ledger(id,telegram_user_id,delta_tokens,reason,ref_id,meta)
    VALUES(gen_random_uuid(),uid,17,'workspace_video_refund',rid,meta);
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'seedance25_video_refund',rid,meta,gen_random_uuid());
        RAISE EXCEPTION 'legacy alias double refund accepted';
    EXCEPTION WHEN unique_violation THEN ASSERT SQLERRM='REFUND_EXISTING_CREDIT_CONFLICT'; END;
    DELETE FROM public.bot_balance_ledger WHERE ref_id=rid AND reason='workspace_video_refund';
    INSERT INTO public.bot_balance_ledger(id,telegram_user_id,delta_tokens,reason,ref_id,meta)
    VALUES(gen_random_uuid(),uid,-17,'seedance25_video',rid,meta);
    BEGIN
        PERFORM public.nabex_seedance25_refund_once(uid,17,'seedance25_video_refund',rid,meta,gen_random_uuid());
        RAISE EXCEPTION 'ambiguous debit accepted';
    EXCEPTION WHEN invalid_parameter_value THEN ASSERT SQLERRM='REFUND_SOURCE_CONFLICT'; END;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=uid)=83;
    ASSERT (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=other_uid)=100;
    RAISE NOTICE 'REFUND SQL CANDIDATE: seven reasons and negative cases passed';
END;
$test$;
