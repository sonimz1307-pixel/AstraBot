BEGIN;
DO $migration$
DECLARE
    original text;
    rewritten text;
    expected text := $gate$(cfg->>'draft_creator_id') IS DISTINCT FROM p_user_id::text$gate$;
BEGIN
    SELECT pg_get_functiondef(p.oid) INTO STRICT original
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='public' AND p.proname='nabex_trend_save';
    IF position(expected in original)=0 OR
       position(expected in substr(original, position(expected in original)+length(expected)))>0 THEN
        RAISE EXCEPTION 'Unexpected draft gate; no changes applied';
    END IF;
    rewritten := replace(original, expected, '(p_user_id IS NULL OR p_user_id <= 0)');
    EXECUTE rewritten;
END
$migration$;
COMMIT;
