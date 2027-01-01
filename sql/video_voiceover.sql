BEGIN;

INSERT INTO storage.buckets (id, name, public)
VALUES ('workspace-voiceover-audio', 'workspace-voiceover-audio', false)
ON CONFLICT (id) DO NOTHING;

DO $block$
BEGIN
    IF EXISTS (SELECT 1 FROM storage.buckets WHERE id = 'workspace-voiceover-audio' AND public) THEN
        RAISE EXCEPTION 'Voiceover audio bucket must be private';
    END IF;
END;
$block$;

CREATE TABLE public.video_voiceover_jobs (
    id uuid PRIMARY KEY,
    user_id bigint NOT NULL,
    billing_user_id bigint NOT NULL,
    source_type text NOT NULL CHECK (source_type IN ('generation', 'upload')),
    source_id uuid NOT NULL,
    text text NOT NULL CHECK (length(text) BETWEEN 1 AND 4000),
    voice_id text NOT NULL,
    original_volume integer NOT NULL CHECK (original_volume BETWEEN 0 AND 100),
    cost_tokens integer NOT NULL CHECK (cost_tokens > 0),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'completed', 'failed')),
    submission_started_at timestamptz,
    task_id text,
    audio_path text,
    output_path text,
    error_message text,
    charged_at timestamptz,
    refunded_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.video_voiceover_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.video_voiceover_jobs FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.video_voiceover_jobs TO service_role;

CREATE FUNCTION public.nabex_video_voiceover_balance(p_id uuid, p_action text)
RETURNS text LANGUAGE plpgsql SECURITY INVOKER
SET search_path TO pg_catalog, public, pg_temp AS $function$
DECLARE
    job public.video_voiceover_jobs%ROWTYPE;
    available bigint;
    change integer;
    ledger_reason text;
BEGIN
    SELECT * INTO STRICT job FROM public.video_voiceover_jobs WHERE id = p_id FOR UPDATE;
    IF p_action = 'charge' THEN
        IF job.status IN ('completed', 'failed') THEN RETURN 'inactive'; END IF;
        IF job.charged_at IS NOT NULL THEN RETURN 'charged'; END IF;
        change := -job.cost_tokens;
        ledger_reason := 'video_voiceover';
    ELSIF p_action = 'refund' THEN
        IF job.refunded_at IS NOT NULL THEN RETURN 'refunded'; END IF;
        IF job.charged_at IS NULL OR job.status <> 'processing' THEN RETURN 'inactive'; END IF;
        change := job.cost_tokens;
        ledger_reason := 'video_voiceover_refund';
    ELSE
        RAISE EXCEPTION 'Unsupported video voiceover balance action' USING ERRCODE = '22023';
    END IF;

    SELECT balance_tokens INTO available FROM public.bot_user_balance
    WHERE telegram_user_id = job.billing_user_id FOR UPDATE;
    IF p_action = 'charge' AND coalesce(available, 0) < job.cost_tokens THEN
        UPDATE public.video_voiceover_jobs SET status = 'failed', error_message = 'Недостаточно токенов.' WHERE id = p_id;
        RETURN 'insufficient';
    END IF;
    IF available IS NULL THEN RAISE EXCEPTION 'Missing video voiceover balance'; END IF;

    UPDATE public.bot_user_balance SET balance_tokens = available + change, updated_at = now()
    WHERE telegram_user_id = job.billing_user_id;
    INSERT INTO public.bot_balance_ledger (id, telegram_user_id, delta_tokens, reason, ref_id, meta)
    VALUES (gen_random_uuid(), job.billing_user_id, change, ledger_reason, p_id,
            jsonb_build_object('provider', 'elevenlabs', 'voice_id', job.voice_id));

    IF p_action = 'charge' THEN
        UPDATE public.video_voiceover_jobs SET status = 'processing', charged_at = now() WHERE id = p_id;
        RETURN 'charged';
    END IF;
    UPDATE public.video_voiceover_jobs SET status = 'failed', refunded_at = now(),
        error_message = 'Не удалось создать озвученное видео. Токены возвращены.' WHERE id = p_id;
    RETURN 'refunded';
END;
$function$;

REVOKE ALL ON FUNCTION public.nabex_video_voiceover_balance(uuid, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_video_voiceover_balance(uuid, text) TO service_role;

COMMIT;
