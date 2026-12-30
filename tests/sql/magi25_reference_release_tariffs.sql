BEGIN;

-- Synthetic rows live only for this transaction. No job is enqueued.
DO $test$
DECLARE
    test_user bigint := 8000000000000 + floor(random() * 1000000000)::bigint;
    job record;
    ref uuid;
    fingerprint text := repeat('a', 64);
    action text;
    result text;
BEGIN
    INSERT INTO public.bot_user_balance (telegram_user_id, balance_tokens) VALUES (test_user, 100);
    FOR job IN
        SELECT * FROM (VALUES
            ('magi-2.5', 5, NULL::int, 7), ('magi-2.5', 5, 12, 12),
            ('muse-video-2', 5, NULL, 2), ('muse-video-2', 10, NULL, 4),
            ('magi-2', 5, NULL, 7)
        ) AS cases(model, seconds, quote, price)
        UNION ALL SELECT 'magi-2', s, NULL, (8*s+4)/5 FROM generate_series(4,30) AS s
    LOOP
        ref := gen_random_uuid();
        INSERT INTO public.workspace_video_generations
            (id, user_id, origin, status, provider, model, duration_sec, magi25_reference_quote_tokens)
        VALUES (ref, test_user, 'workspace', 'failed', 'magi2', job.model, job.seconds, job.quote);

        IF job.quote IS NOT NULL OR job.model = 'muse-video-2' THEN
            BEGIN
                PERFORM public.nabex_magi2_workspace_settle(test_user,ref,7,'charge',fingerprint,gen_random_uuid());
                RAISE EXCEPTION 'Incorrect amount accepted for %', job.model;
            EXCEPTION WHEN invalid_parameter_value THEN NULL;
            END;
        END IF;
        FOREACH action IN ARRAY ARRAY['charge','charge','refund','refund'] LOOP
            result := public.nabex_magi2_workspace_settle(test_user,ref,job.price,action,fingerprint,gen_random_uuid());
            IF result IS NULL OR result NOT IN ('charged','already_charged','refunded','already_refunded') THEN
                RAISE EXCEPTION 'Unexpected settlement result %', result;
            END IF;
            IF (SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id=test_user)
               IS DISTINCT FROM (CASE WHEN action='charge' THEN 100-job.price ELSE 100 END) THEN
                RAISE EXCEPTION 'Balance mismatch for %, % seconds', job.model, job.seconds;
            END IF;
        END LOOP;
        IF (SELECT count(*) = 2
                   AND count(*) FILTER (WHERE reason='magi2_video' AND delta_tokens=-job.price) = 1
                   AND count(*) FILTER (WHERE reason='magi2_video_refund' AND delta_tokens=job.price) = 1
                   AND bool_and(meta->>'model' IS NOT DISTINCT FROM job.model)
              FROM public.bot_balance_ledger WHERE ref_id=ref) IS NOT TRUE THEN
            RAISE EXCEPTION 'Ledger mismatch for %, % seconds', job.model, job.seconds;
        END IF;
    END LOOP;
END;
$test$;
ROLLBACK;
