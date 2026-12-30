BEGIN;

DO $migration$
DECLARE
    settlement regprocedure := 'public.nabex_magi2_workspace_settle(bigint,uuid,integer,text,text,uuid)'::regprocedure;
    definition text := pg_get_functiondef(settlement);
    old_guard constant text := 'OR p_amount IS NULL OR NOT (';
    new_guard constant text := $guard$OR p_amount IS NULL OR (CASE
      WHEN EXISTS (
          SELECT 1 FROM public.workspace_video_generations AS g
          WHERE g.id::text = p_ref_id::text AND g.provider = 'magi2' AND g.model = 'muse-video-2'
      ) THEN NOT EXISTS (
          SELECT 1 FROM public.workspace_video_generations AS g
          WHERE g.id::text = p_ref_id::text AND g.provider = 'magi2' AND g.model = 'muse-video-2'
            AND ((g.duration_sec = 5 AND p_amount = 2) OR (g.duration_sec = 10 AND p_amount = 4))
      )
      ELSE NOT ($guard$;
    new_end constant text := ') END) OR p_action IS NULL';
    old_model constant text := $model$'model', CASE WHEN EXISTS ($model$;
    new_model constant text := $model$'model', CASE WHEN EXISTS (
          SELECT 1 FROM public.workspace_video_generations AS g
          WHERE g.id::text = p_ref_id::text AND g.provider = 'magi2' AND g.model = 'muse-video-2'
      ) THEN 'muse-video-2' WHEN EXISTS ($model$;
BEGIN
    IF strpos(definition, new_guard) > 0 AND strpos(definition, new_model) > 0 THEN RETURN; END IF;
    -- The preceding MAGI price and model migrations must already be installed.
    IF length(definition) - length(replace(definition, old_guard, '')) <> length(old_guard)
       OR length(definition) - length(replace(definition, old_model, '')) <> length(old_model) THEN
        RAISE EXCEPTION 'Unexpected video settlement definition';
    END IF;
    definition := replace(definition, old_guard, new_guard);
    IF regexp_count(definition, '\)\s+OR p_action IS NULL') <> 1 THEN
        RAISE EXCEPTION 'Unexpected end of video price guard';
    END IF;
    definition := regexp_replace(definition, '\)\s+OR p_action IS NULL', new_end);
    EXECUTE replace(definition, old_model, new_model);
END;
$migration$;

COMMIT;
