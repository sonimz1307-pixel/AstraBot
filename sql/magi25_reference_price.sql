BEGIN;

ALTER TABLE public.workspace_video_generations
    ADD COLUMN IF NOT EXISTS magi25_reference_quote_tokens integer
    CHECK (magi25_reference_quote_tokens IS NULL OR
           (magi25_reference_quote_tokens > 0 AND model = 'magi-2.5' AND provider = 'magi2'));

-- Preserve the historical tariff guard for already accepted jobs and other MAGI requests.
DO $migration$
DECLARE
    definition text := pg_get_functiondef(
        'public.nabex_magi2_workspace_settle(bigint,uuid,integer,text,text,uuid)'::regprocedure);
    legacy_guard text := $old$NOT (
           (p_amount BETWEEN 12 AND 90 AND p_amount % 3 = 0)
           OR EXISTS (
               SELECT 1 FROM generate_series(4, 30) AS duration(seconds)
               WHERE p_amount = (7 * duration.seconds + 4) / 5
           )
       )$old$;
    quote_guard text := $new$COALESCE((
           SELECT p_amount <> g.magi25_reference_quote_tokens
           FROM public.workspace_video_generations AS g
           WHERE g.id::text = p_ref_id::text AND g.model = 'magi-2.5' AND g.provider = 'magi2'
       ), $new$ || legacy_guard || ')';
BEGIN
    IF strpos(definition, quote_guard) > 0 THEN RETURN; END IF;
    IF length(definition) - length(replace(definition, legacy_guard, '')) <> length(legacy_guard) THEN
        RAISE EXCEPTION 'Unexpected MAGI price guard';
    END IF;
    EXECUTE replace(definition, legacy_guard, quote_guard);
END;
$migration$;

NOTIFY pgrst, 'reload schema';
COMMIT;
