BEGIN;

-- Keep the existing lock, price checks, balance update and idempotency contract.
-- Older entries may have no workspace row; those jobs all used MAGI-2.
DO $migration$
DECLARE
    existing text := pg_get_functiondef(
        'public.nabex_magi2_workspace_settle(bigint,uuid,integer,text,text,uuid)'::regprocedure
    );
    old_fragment constant text := $old$'model', 'magi-2', 'request_fingerprint'$old$;
    new_fragment constant text := $new$'model', CASE WHEN EXISTS (
                                SELECT 1 FROM public.workspace_video_generations AS g
                                WHERE g.id::text = p_ref_id::text AND g.model = 'magi-2.5' AND g.provider = 'magi2'
                            ) THEN 'magi-2.5' ELSE 'magi-2' END, 'request_fingerprint'$new$;
BEGIN
    IF strpos(existing, new_fragment) > 0 THEN RETURN; END IF;
    IF length(existing) - length(replace(existing, old_fragment, '')) <> length(old_fragment) THEN
        RAISE EXCEPTION 'Unexpected MAGI billing function: inspect ledger metadata before migrating';
    END IF;
    EXECUTE replace(existing, old_fragment, new_fragment);
END;
$migration$;

COMMIT;
