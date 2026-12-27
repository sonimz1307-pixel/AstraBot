-- Schema-only fixture for the two Workshop RPCs; no account or media data.
CREATE TABLE public.trends (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    creator_id bigint NOT NULL,
    slug text NOT NULL,
    type text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    category text DEFAULT ''::text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    language text DEFAULT 'ru'::text NOT NULL,
    content_attributes jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'draft'::text NOT NULL,
    current_version_id uuid,
    creator_markup_tokens integer DEFAULT 0 NOT NULL,
    video_cover_asset_id uuid,
    likes_count bigint DEFAULT 0 NOT NULL,
    successful_runs bigint DEFAULT 0 NOT NULL,
    views_count bigint DEFAULT 0 NOT NULL,
    trend_score numeric DEFAULT 0 NOT NULL,
    featured boolean DEFAULT false NOT NULL,
    moderation_reason text,
    published_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    draft_version_id uuid,
    pending_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    rejection_reason text,
    review_pending boolean DEFAULT false NOT NULL,
    review_version_id uuid,
    review_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_moderated_at timestamp with time zone,
    CONSTRAINT trends_creator_markup_tokens_check CHECK ((creator_markup_tokens >= 0)),
    CONSTRAINT trends_likes_count_check CHECK ((likes_count >= 0)),
    CONSTRAINT trends_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'test_required'::text, 'test_running'::text, 'ready_for_review'::text, 'moderation'::text, 'published'::text, 'rejected'::text, 'hidden'::text, 'suspended'::text, 'archived'::text]))),
    CONSTRAINT trends_successful_runs_check CHECK ((successful_runs >= 0)),
    CONSTRAINT trends_type_check CHECK ((type = ANY (ARRAY['photo'::text, 'video'::text])))
);

CREATE TABLE public.trend_creators (
    user_id bigint NOT NULL,
    display_name text DEFAULT ''::text NOT NULL,
    username text,
    avatar_url text,
    status text DEFAULT 'active'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trend_creators_status_check CHECK ((status = ANY (ARRAY['active'::text, 'suspended'::text]))),
    CONSTRAINT trend_creators_user_id_check CHECK ((user_id > 0))
);

CREATE TABLE public.trend_settings (
    singleton boolean DEFAULT true NOT NULL,
    config jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trend_settings_singleton_check CHECK (singleton)
);

CREATE TABLE public.trend_versions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trend_id uuid NOT NULL,
    version_number integer NOT NULL,
    model_key text NOT NULL,
    recipe_json jsonb NOT NULL,
    recipe_hash text NOT NULL,
    preview_generation_id text,
    preview_asset_id uuid,
    status text DEFAULT 'test_required'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trend_versions_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'test_required'::text, 'test_running'::text, 'ready_for_review'::text, 'moderation'::text, 'published'::text, 'rejected'::text]))),
    CONSTRAINT trend_versions_version_number_check CHECK ((version_number > 0))
);

CREATE TABLE public.trend_enabled_models (
    model_key text NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    creation_enabled boolean DEFAULT false NOT NULL,
    media_type text NOT NULL,
    capabilities jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trend_enabled_models_media_type_check CHECK ((media_type = ANY (ARRAY['photo'::text, 'video'::text])))
);

CREATE TABLE public.trend_assets (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    owner_id bigint NOT NULL,
    trend_id uuid NOT NULL,
    trend_version_id uuid,
    kind text NOT NULL,
    result_type text NOT NULL,
    bucket text NOT NULL,
    storage_key text NOT NULL,
    content_type text NOT NULL,
    size_bytes bigint NOT NULL,
    sha256 text NOT NULL,
    generation_id text,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT trend_assets_check CHECK ((((kind = ANY (ARRAY['preview'::text, 'cover'::text])) AND (bucket = 'trend-public'::text)) OR ((kind = ANY (ARRAY['fixed'::text, 'input'::text, 'test_input'::text])) AND (bucket = 'trend-private'::text)))),
    CONSTRAINT trend_assets_kind_check CHECK ((kind = ANY (ARRAY['fixed'::text, 'input'::text, 'test_input'::text, 'preview'::text, 'cover'::text]))),
    CONSTRAINT trend_assets_owner_id_check CHECK ((owner_id > 0)),
    CONSTRAINT trend_assets_result_type_check CHECK ((result_type = ANY (ARRAY['image'::text, 'video'::text, 'audio'::text]))),
    CONSTRAINT trend_assets_size_bytes_check CHECK ((size_bytes > 0))
);

CREATE TABLE public.trend_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    trend_id uuid NOT NULL,
    trend_version_id uuid NOT NULL,
    creator_id bigint NOT NULL,
    buyer_user_id bigint NOT NULL,
    generation_id text,
    idempotency_key text NOT NULL,
    request_hash text NOT NULL,
    is_test boolean DEFAULT false NOT NULL,
    status text DEFAULT 'reserved'::text NOT NULL,
    base_tokens integer NOT NULL,
    markup_tokens integer NOT NULL,
    total_tokens integer NOT NULL,
    eligible_debited_tokens bigint DEFAULT 0 NOT NULL,
    creator_reward_kopecks bigint DEFAULT 0 NOT NULL,
    financial_snapshot_json jsonb NOT NULL,
    input_assets_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    generation_metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    result_asset_id uuid,
    result_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    error text,
    reward_status text DEFAULT 'none'::text NOT NULL,
    reward_release_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    lease_owner text,
    lease_until timestamp with time zone,
    dispatch_attempts integer DEFAULT 0 NOT NULL,
    CONSTRAINT trend_runs_base_tokens_check CHECK ((base_tokens > 0)),
    CONSTRAINT trend_runs_buyer_user_id_check CHECK ((buyer_user_id > 0)),
    CONSTRAINT trend_runs_check CHECK ((total_tokens = (base_tokens + markup_tokens))),
    CONSTRAINT trend_runs_check1 CHECK (((NOT is_test) OR (buyer_user_id = creator_id))),
    CONSTRAINT trend_runs_check2 CHECK (((buyer_user_id <> creator_id) OR ((markup_tokens = 0) AND (creator_reward_kopecks = 0)))),
    CONSTRAINT trend_runs_creator_reward_kopecks_check CHECK ((creator_reward_kopecks >= 0)),
    CONSTRAINT trend_runs_eligible_debited_tokens_check CHECK ((eligible_debited_tokens >= 0)),
    CONSTRAINT trend_runs_idempotency_key_check CHECK (((length(idempotency_key) >= 8) AND (length(idempotency_key) <= 200))),
    CONSTRAINT trend_runs_markup_tokens_check CHECK ((markup_tokens >= 0)),
    CONSTRAINT trend_runs_reward_status_check CHECK ((reward_status = ANY (ARRAY['none'::text, 'pending'::text, 'available'::text, 'reversed'::text]))),
    CONSTRAINT trend_runs_status_check CHECK ((status = ANY (ARRAY['reserved'::text, 'submitting'::text, 'queued'::text, 'running'::text, 'needs_reconciliation'::text, 'completed'::text, 'failed'::text, 'refunded'::text, 'cancelled'::text])))
);

ALTER TABLE public.trends ADD PRIMARY KEY (id);

CREATE OR REPLACE FUNCTION public.nabex_trend_save(p_user_id bigint, p_trend_id uuid, p_media_type text, p_metadata jsonb, p_recipe jsonb, p_slots jsonb, p_fixed jsonb, p_recipe_hash text, p_expected_revision bigint DEFAULT NULL::bigint)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE t public.trends; cfg jsonb; v public.trend_versions; vid uuid; sid uuid; x jsonb; aid uuid; meta jsonb; markup integer; n integer; model public.trend_enabled_models;
BEGIN
 SELECT config INTO cfg FROM public.trend_settings WHERE singleton FOR SHARE;
 IF NOT coalesce((cfg->>'marketplace_enabled')::boolean,false) OR (CASE WHEN cfg ? 'draft_creator_id' THEN (cfg->>'draft_creator_id') IS DISTINCT FROM p_user_id::text ELSE NOT coalesce((cfg->>'creation_enabled')::boolean,false) END) THEN RAISE EXCEPTION 'TREND_UNAVAILABLE'; END IF;
 IF NOT EXISTS(SELECT 1 FROM public.trend_creators WHERE user_id=p_user_id AND status='active') THEN RAISE EXCEPTION 'TREND_FORBIDDEN'; END IF;
 IF p_media_type NOT IN ('photo','video') OR jsonb_typeof(p_metadata)<>'object' THEN RAISE EXCEPTION 'TREND_INVALID'; END IF;
 IF p_trend_id IS NULL THEN
   PERFORM pg_advisory_xact_lock(hashtextextended('trend-create:'||p_user_id::text,0));
   IF (SELECT count(*) FROM public.trends WHERE creator_id=p_user_id AND created_at>now()-interval '24 hours')>=30 THEN RAISE EXCEPTION 'TREND_RATE_LIMIT'; END IF;
   INSERT INTO public.trends(creator_id,slug,type,title) VALUES(p_user_id,'trend-'||replace(gen_random_uuid()::text,'-',''),p_media_type,coalesce(p_metadata->>'title','')) RETURNING * INTO t;
 ELSE
   SELECT * INTO t FROM public.trends WHERE id=p_trend_id FOR UPDATE;
   IF NOT FOUND OR t.deleted_at IS NOT NULL THEN RAISE EXCEPTION 'TREND_NOT_FOUND'; END IF;
   IF t.creator_id<>p_user_id THEN RAISE EXCEPTION 'TREND_FORBIDDEN'; END IF;
   IF t.status='suspended' THEN RAISE EXCEPTION 'TREND_FORBIDDEN'; END IF;
   IF p_expected_revision IS NOT NULL AND t.revision<>p_expected_revision THEN RAISE EXCEPTION 'TREND_CONFLICT'; END IF;
 END IF;
 markup:=coalesce((p_metadata->>'creator_markup_tokens')::integer,t.creator_markup_tokens);
 IF markup<coalesce((cfg->>'min_markup_tokens')::integer,0) OR markup>coalesce((cfg->>'max_markup_tokens')::integer,1000) OR (markup=0 AND NOT coalesce((cfg->>'allow_zero_markup')::boolean,true)) THEN RAISE EXCEPTION 'TREND_INVALID: markup'; END IF;
 meta:=p_metadata-'creator_markup_tokens';
 -- Full-form clients may resend unchanged metadata; do not revoke moderation.
 SELECT coalesce(jsonb_object_agg(e.key,e.value),'{}') INTO meta FROM jsonb_each(meta) e WHERE e.value IS DISTINCT FROM ((to_jsonb(t)||t.pending_metadata)->e.key);
 IF meta ? 'video_cover_asset_id' AND meta->>'video_cover_asset_id' IS NOT NULL THEN
  IF t.type<>'video' OR NOT EXISTS(SELECT 1 FROM public.trend_assets a WHERE a.id=(meta->>'video_cover_asset_id')::uuid AND a.trend_id=t.id AND a.owner_id=p_user_id AND a.kind='cover' AND a.result_type='image' AND a.deleted_at IS NULL) THEN RAISE EXCEPTION 'TREND_INVALID: cover'; END IF;
 END IF;
 IF t.current_version_id IS NOT NULL THEN
   UPDATE public.trends SET pending_metadata=pending_metadata||meta WHERE id=t.id;
 ELSE
   UPDATE public.trends SET title=coalesce(meta->>'title',title),description=coalesce(meta->>'description',description),category=coalesce(meta->>'category',category),language=coalesce(meta->>'language',language),
    tags=CASE WHEN meta ? 'tags' THEN ARRAY(SELECT jsonb_array_elements_text(meta->'tags')) ELSE tags END,
    content_attributes=coalesce(meta->'content_attributes',content_attributes),video_cover_asset_id=CASE WHEN meta ? 'video_cover_asset_id' THEN (meta->>'video_cover_asset_id')::uuid ELSE video_cover_asset_id END WHERE id=t.id;
 END IF;
 IF p_recipe IS NOT NULL THEN
  SELECT * INTO model FROM public.trend_enabled_models WHERE model_key=p_recipe->>'model_key' FOR SHARE;
  IF NOT FOUND OR NOT model.enabled OR NOT model.creation_enabled OR model.media_type<>t.type THEN RAISE EXCEPTION 'TREND_UNAVAILABLE: model'; END IF;
  SELECT * INTO v FROM public.trend_versions WHERE id=coalesce(t.draft_version_id,t.current_version_id);
  IF v.id IS NULL OR v.recipe_hash<>p_recipe_hash THEN
   SELECT coalesce(max(version_number),0)+1 INTO n FROM public.trend_versions WHERE trend_id=t.id;
   INSERT INTO public.trend_versions(trend_id,version_number,model_key,recipe_json,recipe_hash) VALUES(t.id,n,model.model_key,p_recipe,p_recipe_hash) RETURNING id INTO vid;
   FOR x IN SELECT value FROM jsonb_array_elements(coalesce(p_slots,'[]')) LOOP
    -- Slot IDs belong to this version. Never reuse a previous version's PK.
    sid:=gen_random_uuid();
    INSERT INTO public.trend_input_slots(id,trend_version_id,position,input_type,title,instruction,required,min_files,max_files,validation_json,provider_mapping)
    VALUES(sid,vid,(x->>'position')::integer,x->>'input_type',x->>'title',coalesce(x->>'instruction',''),coalesce((x->>'required')::boolean,true),coalesce((x->>'min_files')::integer,CASE WHEN coalesce((x->>'required')::boolean,true) THEN 1 ELSE 0 END),coalesce((x->>'max_files')::integer,1),coalesce(x->'validation_json','{}'),coalesce(x->'provider_mapping','"references"'));
   END LOOP;
   n:=0;
   FOR x IN SELECT value FROM jsonb_array_elements(coalesce(p_fixed,'[]')) LOOP
    aid:=(x->>'asset_id')::uuid;
    IF NOT EXISTS(SELECT 1 FROM public.trend_assets WHERE id=aid AND owner_id=p_user_id AND trend_id=t.id AND kind='fixed' AND result_type='image' AND deleted_at IS NULL) THEN RAISE EXCEPTION 'TREND_INVALID: fixed asset'; END IF;
    INSERT INTO public.trend_fixed_assets(trend_version_id,asset_id,position,provider_mapping) VALUES(vid,aid,coalesce((x->>'position')::integer,n),coalesce(x->'provider_mapping','"references"'));
    n:=n+1;
   END LOOP;
   UPDATE public.trends SET draft_version_id=vid,status=CASE WHEN current_version_id IS NULL THEN 'test_required' ELSE status END WHERE id=t.id;
  END IF;
 END IF;
 -- Markup-only edits need no moderation and do not invalidate a pending review.
 UPDATE public.trends SET creator_markup_tokens=markup,revision=revision+1,updated_at=now(),
 review_pending=CASE WHEN meta<>'{}' OR vid IS NOT NULL THEN false ELSE review_pending END WHERE id=t.id RETURNING * INTO t;
 RETURN to_jsonb(t);
END $function$
;

CREATE OR REPLACE FUNCTION public.nabex_trend_creator_cards(p_user_id bigint)
 RETURNS SETOF jsonb
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 SELECT to_jsonb(t)||jsonb_build_object(
  'earned_kopecks',coalesce(sum(r.creator_reward_kopecks) FILTER(WHERE r.reward_status IN ('pending','available')),0),
  'failed_generations',count(r.id) FILTER(WHERE r.status IN ('failed','refunded','cancelled')))
 FROM public.trends t LEFT JOIN public.trend_runs r ON r.trend_id=t.id AND NOT r.is_test
 WHERE t.creator_id=p_user_id AND t.deleted_at IS NULL
 GROUP BY t.id ORDER BY t.created_at DESC,t.id LIMIT 200;
$function$
;
