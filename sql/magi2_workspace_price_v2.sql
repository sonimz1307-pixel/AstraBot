BEGIN;

DO $migration$
DECLARE
    existing text := pg_get_functiondef(
        'public.nabex_magi2_workspace_settle(bigint,uuid,integer,text,text,uuid)'::regprocedure
    );
    old_guard constant text := 'p_amount NOT BETWEEN 12 AND 90 OR p_amount % 3 <> 0';
    new_guard constant text := $guard$NOT (
           (p_amount BETWEEN 12 AND 90 AND p_amount % 3 = 0)
           OR EXISTS (
               SELECT 1 FROM generate_series(4, 30) AS duration(seconds)
               WHERE p_amount = (7 * duration.seconds + 4) / 5
           )
       )$guard$;
BEGIN
    IF strpos(existing, new_guard) > 0 THEN
        RETURN;
    END IF;
    IF length(existing) - length(replace(existing, old_guard, '')) <> length(old_guard) THEN
        RAISE EXCEPTION 'Unexpected MAGI-2 billing price validation';
    END IF;
    EXECUTE replace(existing, old_guard, new_guard);
END;
$migration$;

NOTIFY pgrst, 'reload schema';
COMMIT;
