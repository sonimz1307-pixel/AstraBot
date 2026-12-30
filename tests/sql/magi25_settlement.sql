DO $test$
DECLARE
    ref uuid;
    version text;
    fingerprint text := repeat('f', 64);
    balance bigint;
BEGIN
    INSERT INTO public.bot_user_balance VALUES (42, 20, now());
    FOREACH version IN ARRAY ARRAY['magi-2', 'magi-2.5'] LOOP
        ref := gen_random_uuid();
        INSERT INTO public.workspace_video_generations VALUES (ref, version, 'magi2');
        IF public.nabex_magi2_workspace_settle(42, ref, 7, 'charge', fingerprint, gen_random_uuid()) <> 'charged'
        THEN RAISE EXCEPTION 'Charge failed for %', version; END IF;
        IF public.nabex_magi2_workspace_settle(42, ref, 7, 'charge', fingerprint, gen_random_uuid()) <> 'already_charged'
        THEN RAISE EXCEPTION 'Charge replay failed for %', version; END IF;
        SELECT balance_tokens INTO STRICT balance FROM public.bot_user_balance WHERE telegram_user_id = 42;
        IF balance <> 13 THEN RAISE EXCEPTION 'Unexpected balance after charge'; END IF;
        IF public.nabex_magi2_workspace_settle(42, ref, 7, 'refund', fingerprint, gen_random_uuid()) <> 'refunded'
        THEN RAISE EXCEPTION 'Refund failed for %', version; END IF;
        IF public.nabex_magi2_workspace_settle(42, ref, 7, 'refund', fingerprint, gen_random_uuid()) <> 'already_refunded'
        THEN RAISE EXCEPTION 'Refund replay failed for %', version; END IF;
        IF (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id = ref) <> 2 OR
           (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id = ref AND meta->>'model' = version) <> 2
        THEN RAISE EXCEPTION 'Unexpected number or model of ledger entries for %', version; END IF;
        SELECT balance_tokens INTO STRICT balance FROM public.bot_user_balance WHERE telegram_user_id = 42;
        IF balance <> 20 THEN RAISE EXCEPTION 'Unexpected balance after refund'; END IF;
    END LOOP;
END;
$test$;
