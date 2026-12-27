BEGIN;

ALTER TABLE public.trend_versions ADD COLUMN IF NOT EXISTS launch_review_required boolean NOT NULL DEFAULT false;

-- The storage journal creates this descriptor only after validation and upload.
CREATE OR REPLACE FUNCTION public.nabex_is_author_preview(
    t public.trends, version_id uuid, asset_id uuid
) RETURNS boolean LANGUAGE sql STABLE SET search_path = public, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM public.trend_assets a
        WHERE a.id = asset_id AND a.trend_version_id = version_id
          AND a.trend_id = t.id AND a.owner_id = t.creator_id
          AND a.kind = 'preview' AND a.bucket = 'trend-public' AND a.deleted_at IS NULL
          AND a.generation_id IS NULL AND a.metadata->>'source' = 'author_submission'
          AND a.result_type = CASE t.type WHEN 'video' THEN 'video' ELSE 'image' END
    )
$$;

CREATE OR REPLACE FUNCTION public.nabex_trend_submit_preview(
    p_user_id bigint, p_trend_id uuid, p_version_id uuid, p_asset_id uuid, p_expected_revision bigint
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = public, pg_temp AS $$
DECLARE
    t public.trends;
    v public.trend_versions;
    meta jsonb;
BEGIN
    SELECT * INTO t FROM public.trends WHERE id = p_trend_id AND deleted_at IS NULL FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'TREND_NOT_FOUND'; END IF;
    IF t.creator_id IS DISTINCT FROM p_user_id OR t.status = 'suspended'
       OR NOT EXISTS (SELECT FROM public.trend_creators WHERE user_id = p_user_id AND status = 'active' FOR SHARE)
    THEN RAISE EXCEPTION 'TREND_FORBIDDEN'; END IF;
    IF t.review_pending THEN
        IF t.review_version_id = p_version_id AND t.review_metadata->>'author_preview_asset_id' = p_asset_id::text
           AND t.review_metadata->>'submission_revision' = p_expected_revision::text
        THEN RETURN to_jsonb(t); END IF;
        RAISE EXCEPTION 'TREND_CONFLICT';
    END IF;
    IF t.revision IS DISTINCT FROM p_expected_revision OR t.draft_version_id IS DISTINCT FROM p_version_id
       OR t.current_version_id = p_version_id THEN RAISE EXCEPTION 'TREND_CONFLICT'; END IF;
    SELECT * INTO v FROM public.trend_versions WHERE id = p_version_id AND trend_id = t.id FOR UPDATE;
    IF NOT FOUND OR v.status NOT IN ('draft','test_required','rejected','ready_for_review')
       OR v.preview_asset_id IS NOT NULL OR NOT public.nabex_is_author_preview(t, v.id, p_asset_id)
    THEN RAISE EXCEPTION 'TREND_INVALID: preview'; END IF;
    meta := jsonb_build_object('title',t.title,'description',t.description,'category',t.category,
        'tags',t.tags,'language',t.language,'content_attributes',t.content_attributes,
        'video_cover_asset_id',t.video_cover_asset_id) || t.pending_metadata ||
        jsonb_build_object('author_preview_asset_id',p_asset_id,'submission_revision',p_expected_revision);
    IF t.type = 'video' AND NOT EXISTS (
        SELECT FROM public.trend_assets WHERE id = (meta->>'video_cover_asset_id')::uuid
        AND trend_id = t.id AND owner_id = p_user_id AND kind = 'cover'
        AND result_type = 'image' AND deleted_at IS NULL
    ) THEN RAISE EXCEPTION 'TREND_COVER_REQUIRED'; END IF;
    UPDATE public.trend_versions SET status = 'moderation' WHERE id = v.id;
    UPDATE public.trends SET review_pending = true, review_version_id = v.id, review_metadata = meta,
        status = CASE WHEN current_version_id IS NULL THEN 'moderation' ELSE status END,
        revision = revision + 1, updated_at = now() WHERE id = t.id RETURNING * INTO t;
    INSERT INTO public.trend_moderation(trend_id,trend_version_id,action,metadata)
        VALUES (t.id,v.id,'creator_submit',jsonb_build_object('user_id',p_user_id,'revision',t.revision));
    RETURN to_jsonb(t);
END $$;
REVOKE ALL ON FUNCTION public.nabex_trend_submit_preview(bigint,uuid,uuid,uuid,bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_trend_submit_preview(bigint,uuid,uuid,uuid,bigint) TO service_role;

-- Preserve the installed test-generation rules. For an author submission the
-- moderator must publish the exact file reviewed, even if a test later completes.
DO $migration$
DECLARE
    original text := pg_get_functiondef('public.nabex_trend_moderate(uuid,text,text,bigint,bigint)'::regprocedure);
    load_version text := 'SELECT * INTO v FROM public.trend_versions WHERE id=t.review_version_id AND trend_id=t.id;';
    next_check text := 'IF NOT EXISTS(SELECT 1 FROM public.trend_creators WHERE user_id=t.creator_id';
    author_gate text := $guard$
        IF t.review_metadata ? 'author_preview_asset_id' THEN
            IF NOT public.nabex_is_author_preview(t, v.id, (t.review_metadata->>'author_preview_asset_id')::uuid)
               OR v.preview_asset_id IS NOT NULL OR v.id IS DISTINCT FROM t.draft_version_id
               OR v.id = t.current_version_id OR v.status <> 'moderation'
            THEN RAISE EXCEPTION 'TREND_INVALID: reviewed preview'; END IF;
            UPDATE public.trend_versions SET preview_asset_id = (t.review_metadata->>'author_preview_asset_id')::uuid,
                launch_review_required = true
            WHERE id = v.id;
        ELSE
    $guard$;
    start_pos integer;
    stop_pos integer;
    test_gate text;
BEGIN
    IF strpos(original,author_gate) > 0 THEN RETURN; END IF;
    start_pos := strpos(original,load_version) + length(load_version);
    stop_pos := strpos(original,next_check);
    IF strpos(original,load_version) = 0 OR stop_pos <= start_pos THEN
        RAISE EXCEPTION 'Unexpected moderator approval function';
    END IF;
    test_gate := substr(original,start_pos,stop_pos-start_pos);
    IF strpos(test_gate,'TREND_TEST_REQUIRED') = 0 OR test_gate ~* '(UPDATE|INSERT|DELETE|EXECUTE) ' THEN
        RAISE EXCEPTION 'Unexpected moderator preview gate';
    END IF;
    EXECUTE overlay(original placing author_gate || test_gate || ' END IF; ' from start_pos for length(test_gate));
END $migration$;

CREATE OR REPLACE FUNCTION public.nabex_trend_allow_author_launch(
    p_trend_id uuid, p_version_id uuid, p_expected_revision bigint, p_admin_id bigint
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = public, pg_temp AS $$
DECLARE t public.trends;
BEGIN
    SELECT * INTO t FROM public.trends WHERE id = p_trend_id AND deleted_at IS NULL FOR UPDATE;
    IF NOT FOUND OR t.status <> 'published' OR t.review_pending OR t.revision IS DISTINCT FROM p_expected_revision
       OR t.current_version_id IS DISTINCT FROM p_version_id OR p_admin_id IS NULL OR p_admin_id <= 0
    THEN RAISE EXCEPTION 'TREND_CONFLICT'; END IF;
    IF NOT EXISTS (SELECT FROM public.trend_creators WHERE user_id=t.creator_id AND status='active' FOR SHARE)
    THEN RAISE EXCEPTION 'TREND_FORBIDDEN'; END IF;
    UPDATE public.trend_versions SET launch_review_required=false
    WHERE id=p_version_id AND trend_id=t.id AND status='published' AND launch_review_required;
    IF NOT FOUND THEN RAISE EXCEPTION 'TREND_CONFLICT'; END IF;
    UPDATE public.trends SET revision=revision+1, updated_at=now() WHERE id=t.id RETURNING * INTO t;
    INSERT INTO public.trend_moderation(trend_id,trend_version_id,admin_id,action,metadata)
        VALUES(t.id,p_version_id,p_admin_id,'allow_launch',jsonb_build_object('revision',t.revision));
    RETURN to_jsonb(t);
END $$;
REVOKE ALL ON FUNCTION public.nabex_trend_allow_author_launch(uuid,uuid,bigint,bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_trend_allow_author_launch(uuid,uuid,bigint,bigint) TO service_role;
COMMIT;
