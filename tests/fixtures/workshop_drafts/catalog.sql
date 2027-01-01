-- The existing catalog RPC and the additional schema needed by the bundle.
DO $roles$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
            EXECUTE format('CREATE ROLE %I', role_name);
        END IF;
    END LOOP;
END
$roles$;
ALTER TABLE public.trend_versions ADD launch_review_required boolean NOT NULL DEFAULT false;
CREATE TABLE public.trend_input_slots (
    trend_version_id uuid NOT NULL,
    position integer NOT NULL,
    input_type text NOT NULL,
    required boolean NOT NULL,
    min_files integer NOT NULL,
    max_files integer NOT NULL
);

CREATE OR REPLACE FUNCTION public.nabex_trend_catalog(p_media_type text DEFAULT ''::text, p_sort text DEFAULT 'trending'::text, p_query text DEFAULT ''::text, p_category text DEFAULT ''::text, p_offset integer DEFAULT 0, p_limit integer DEFAULT 24)
 RETURNS SETOF trends
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
 WITH cfg AS (SELECT config->'ranking_coefficients' AS c FROM public.trend_settings WHERE singleton), ranked AS (
 SELECT t.*, (coalesce((cfg.c->>'uses')::numeric,(cfg.c->>'successful_runs')::numeric,20)*t.successful_runs+coalesce((cfg.c->>'likes')::numeric,1)*t.likes_count+coalesce((cfg.c->>'freshness')::numeric,10)) /
 power(1+greatest(0,extract(epoch FROM now()-coalesce(t.published_at,t.created_at))/3600)/greatest(1,coalesce((cfg.c->>'half_life_hours')::numeric,72)),1.25) AS score
 FROM public.trends t CROSS JOIN cfg WHERE t.status='published' AND t.deleted_at IS NULL AND t.current_version_id IS NOT NULL
 AND (p_media_type='' OR t.type=p_media_type) AND (p_category='' OR t.category=p_category)
 AND (p_query='' OR t.title ILIKE '%'||replace(replace(replace(p_query,'\','\\'),'%','\%'),'_','\_')||'%' OR t.description ILIKE '%'||replace(replace(replace(p_query,'\','\\'),'%','\%'),'_','\_')||'%')
 AND (p_sort<>'featured' OR t.featured))
 SELECT t FROM ranked r JOIN public.trends t ON t.id=r.id
 ORDER BY CASE WHEN p_sort='new' THEN extract(epoch FROM t.published_at) WHEN p_sort='popular' THEN t.successful_runs WHEN p_sort='loved' THEN t.likes_count ELSE r.score END DESC,t.id
 LIMIT greatest(1,least(p_limit,48)) OFFSET greatest(0,least(p_offset,10000));
$function$
;
