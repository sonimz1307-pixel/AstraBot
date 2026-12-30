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
    guard_start constant text := 'OR p_amount IS NULL OR ';
    guard_end constant text := ' OR p_action IS NULL';
    quote_start constant text := $quote$COALESCE((
           SELECT p_amount <> g.magi25_reference_quote_tokens
           FROM public.workspace_video_generations AS g
           WHERE g.id::text = p_ref_id::text AND g.model = 'magi-2.5' AND g.provider = 'magi2'
       ), $quote$;
    start_at integer;
    end_at integer;
    previous_guard text;
BEGIN
    -- Keep the installed price predicate verbatim, including independent release tariffs.
    IF length(definition) - length(replace(definition, guard_start, '')) <> length(guard_start)
       OR length(definition) - length(replace(definition, guard_end, '')) <> length(guard_end) THEN
        RAISE EXCEPTION 'Unexpected MAGI price validation boundaries';
    END IF;
    start_at := strpos(definition, guard_start) + length(guard_start);
    end_at := strpos(definition, guard_end);
    IF end_at <= start_at THEN RAISE EXCEPTION 'Unexpected MAGI price guard order'; END IF;
    previous_guard := substring(definition FROM start_at FOR end_at - start_at);
    IF starts_with(previous_guard, quote_start) THEN RETURN; END IF;
    IF NOT (starts_with(previous_guard, 'NOT (') OR starts_with(previous_guard, '(CASE'))
       OR strpos(previous_guard, 'p_amount BETWEEN 12 AND 90') = 0
       OR strpos(previous_guard, '7 * duration.seconds') = 0
       OR strpos(previous_guard, 'magi25_reference_quote_tokens') > 0 THEN
        RAISE EXCEPTION 'Unexpected MAGI price guard';
    END IF;
    EXECUTE overlay(definition placing quote_start || previous_guard || ')' from start_at for end_at - start_at);
END;
$migration$;

NOTIFY pgrst, 'reload schema';
COMMIT;
