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
DO $test$
DECLARE
    ref uuid;
    price integer;
    fingerprint text := repeat('a', 64);
BEGIN
    FOREACH price IN ARRAY ARRAY[8, 12] LOOP
        ref := gen_random_uuid();
        INSERT INTO public.workspace_video_generations (id, model, provider, magi25_reference_quote_tokens)
        VALUES (ref, 'magi-2.5', 'magi2', price);
        BEGIN
            PERFORM public.nabex_magi2_workspace_settle(42, ref, 7, 'charge', fingerprint, gen_random_uuid());
            RAISE EXCEPTION 'Accepted incorrect reference price';
        EXCEPTION WHEN invalid_parameter_value THEN NULL;
        END;
        IF public.nabex_magi2_workspace_settle(42, ref, price, 'charge', fingerprint, gen_random_uuid()) <> 'charged'
        OR public.nabex_magi2_workspace_settle(42, ref, price, 'charge', fingerprint, gen_random_uuid()) <> 'already_charged'
        THEN RAISE EXCEPTION 'Reference charge or replay failed'; END IF;
        IF public.nabex_magi2_workspace_settle(42, ref, price, 'refund', fingerprint, gen_random_uuid()) <> 'refunded'
        OR public.nabex_magi2_workspace_settle(42, ref, price, 'refund', fingerprint, gen_random_uuid()) <> 'already_refunded'
        THEN RAISE EXCEPTION 'Reference refund or replay failed'; END IF;
        IF (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id = 42) <> 20
        OR (SELECT count(*) FROM public.bot_balance_ledger WHERE ref_id = ref) <> 2
        THEN RAISE EXCEPTION 'Unexpected reference ledger balance'; END IF;
    END LOOP;
END;
$test$;
