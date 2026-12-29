BEGIN;

CREATE TABLE IF NOT EXISTS public.video_dubbing_jobs (
    id uuid PRIMARY KEY,
    user_id bigint NOT NULL,
    billing_user_id bigint NOT NULL,
    source_upload_id uuid NOT NULL,
    target_language text NOT NULL,
    duration_sec integer NOT NULL CHECK (duration_sec BETWEEN 4 AND 360),
    cost_tokens integer NOT NULL CHECK (cost_tokens = (duration_sec + 4) / 5),
    chat_id bigint,
    status text NOT NULL DEFAULT 'quoted'
        CHECK (status IN ('quoted', 'queued', 'processing', 'completed', 'failed')),
    task_id text,
    video_url text,
    subtitles_url text,
    error_message text,
    charged_at timestamptz,
    refunded_at timestamptz,
    video_sent boolean NOT NULL DEFAULT false,
    subtitles_sent boolean NOT NULL DEFAULT false,
    failure_sent boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.video_dubbing_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.video_dubbing_jobs FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.video_dubbing_jobs TO service_role;

CREATE OR REPLACE FUNCTION public.nabex_video_dubbing_balance(p_id uuid, p_action text)
RETURNS text LANGUAGE plpgsql SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $function$
DECLARE
    job public.video_dubbing_jobs%ROWTYPE;
    available bigint;
    change integer;
    reason text;
BEGIN
    SELECT * INTO STRICT job FROM public.video_dubbing_jobs WHERE id = p_id FOR UPDATE;
    IF p_action = 'charge' THEN
        IF job.refunded_at IS NOT NULL THEN RETURN 'refunded'; END IF;
        IF job.charged_at IS NOT NULL THEN RETURN 'charged'; END IF;
        IF job.status NOT IN ('queued', 'processing') THEN RETURN 'inactive'; END IF;
        change := -job.cost_tokens;
        reason := 'video_dubbing';
    ELSIF p_action = 'refund' THEN
        IF job.refunded_at IS NOT NULL THEN RETURN 'refunded'; END IF;
        IF job.charged_at IS NULL OR job.status = 'completed' THEN RETURN 'inactive'; END IF;
        change := job.cost_tokens;
        reason := 'video_dubbing_refund';
    ELSE
        RAISE EXCEPTION 'Unsupported video dubbing billing action' USING ERRCODE = '22023';
    END IF;

    SELECT balance_tokens INTO available FROM public.bot_user_balance
    WHERE telegram_user_id = job.billing_user_id FOR UPDATE;
    IF p_action = 'charge' AND coalesce(available, 0) < job.cost_tokens THEN
        UPDATE public.video_dubbing_jobs SET status = 'failed', error_message = 'Недостаточно токенов.' WHERE id = p_id;
        RETURN 'insufficient';
    END IF;
    IF available IS NULL THEN RAISE EXCEPTION 'Missing video dubbing balance'; END IF;

    UPDATE public.bot_user_balance SET balance_tokens = available + change, updated_at = now()
    WHERE telegram_user_id = job.billing_user_id;
    INSERT INTO public.bot_balance_ledger (id, telegram_user_id, delta_tokens, reason, ref_id, meta)
    VALUES (gen_random_uuid(), job.billing_user_id, change, reason, job.id,
            jsonb_build_object('provider', 'toapis', 'model', 'doubao-seed-audio-1-5',
                               'target_language', job.target_language));
    IF p_action = 'charge' THEN
        UPDATE public.video_dubbing_jobs SET status = 'processing', charged_at = now() WHERE id = p_id;
        RETURN 'charged';
    END IF;
    UPDATE public.video_dubbing_jobs SET status = 'failed', refunded_at = now(),
        error_message = 'Перевод не удался. Токены возвращены.' WHERE id = p_id;
    RETURN 'refunded';
END;
$function$;

REVOKE ALL ON FUNCTION public.nabex_video_dubbing_balance(uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_video_dubbing_balance(uuid, text) TO service_role;

COMMIT;
