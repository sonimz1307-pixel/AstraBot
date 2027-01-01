BEGIN;

CREATE OR REPLACE FUNCTION public.nabex_trend_catalog_bundle(
    p_media_type text,
    p_sort text,
    p_query text,
    p_category text,
    p_offset integer,
    p_limit integer,
    p_photo_ids uuid[],
    p_photo_launch_ids uuid[]
)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH settings AS MATERIALIZED (
        SELECT config FROM public.trend_settings WHERE singleton
    ), selected AS MATERIALIZED (
        SELECT to_jsonb(t) - 'ordinality' AS card_data, t.ordinality AS position
        FROM public.nabex_trend_catalog(p_media_type, p_sort, p_query, p_category, p_offset, p_limit)
             WITH ORDINALITY AS t
        WHERE p_photo_ids IS NULL
        UNION ALL
        -- The API keeps the existing collection search, ranking and pagination.
        SELECT to_jsonb(t), NULL::bigint
        FROM public.trends AS t
        WHERE p_photo_ids IS NOT NULL AND t.id = ANY(p_photo_ids)
          AND t.type = 'photo' AND t.status = 'published'
          AND t.deleted_at IS NULL AND t.current_version_id IS NOT NULL
    ), versions AS MATERIALIZED (
        SELECT v.*
        FROM public.trend_versions AS v
        WHERE v.id IN (SELECT (card_data->>'current_version_id')::uuid FROM selected)
    ), asset_ids AS (
        SELECT preview_asset_id AS id FROM versions
        UNION
        SELECT (card_data->>'video_cover_asset_id')::uuid FROM selected WHERE card_data->>'type' = 'video'
    ), slot_versions AS (
        SELECT (card_data->>'current_version_id')::uuid AS id
        FROM selected
        WHERE card_data->>'type' = 'photo' AND (card_data->>'id')::uuid = ANY(p_photo_launch_ids)
    )
    SELECT jsonb_build_object(
        'settings', coalesce((SELECT config FROM settings), '{}'::jsonb),
        'trends', coalesce((SELECT jsonb_agg(card_data ORDER BY position) FROM selected), '[]'::jsonb),
        'versions', coalesce((SELECT jsonb_agg(jsonb_build_object(
            'id', v.id, 'trend_id', v.trend_id, 'model_key', v.model_key,
            'recipe_json', v.recipe_json, 'recipe_hash', v.recipe_hash,
            'preview_asset_id', v.preview_asset_id, 'status', v.status,
            'launch_review_required', to_jsonb(v)->'launch_review_required'
        )) FROM versions AS v), '[]'::jsonb),
        'models', coalesce((SELECT jsonb_agg(jsonb_build_object('model_key', m.model_key, 'enabled', m.enabled))
            FROM public.trend_enabled_models AS m WHERE m.model_key IN (SELECT model_key FROM versions)), '[]'::jsonb),
        'assets', coalesce((SELECT jsonb_agg(jsonb_build_object(
            'id', a.id, 'trend_id', a.trend_id, 'kind', a.kind, 'bucket', a.bucket,
            'storage_key', a.storage_key, 'deleted_at', a.deleted_at
        )) FROM public.trend_assets AS a WHERE a.id IN (SELECT id FROM asset_ids)), '[]'::jsonb),
        'creators', coalesce((SELECT jsonb_agg(jsonb_build_object(
            'user_id', c.user_id, 'display_name', c.display_name, 'username', c.username,
            'avatar_url', c.avatar_url, 'status', c.status
        )) FROM public.trend_creators AS c WHERE c.user_id IN (SELECT (card_data->>'creator_id')::bigint FROM selected)), '[]'::jsonb),
        'slots', coalesce((SELECT jsonb_agg(jsonb_build_object(
            'trend_version_id', s.trend_version_id, 'position', s.position, 'input_type', s.input_type,
            'required', s.required, 'min_files', s.min_files, 'max_files', s.max_files
        )) FROM public.trend_input_slots AS s WHERE s.trend_version_id IN (SELECT id FROM slot_versions)), '[]'::jsonb)
    );
$$;

REVOKE ALL ON FUNCTION public.nabex_trend_catalog_bundle(text, text, text, text, integer, integer, uuid[], uuid[])
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_trend_catalog_bundle(text, text, text, text, integer, integer, uuid[], uuid[])
    TO service_role;

COMMIT;
