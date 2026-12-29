BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

-- The feature is off until an administrator sets the flag. Capture it when the
-- purchase is recorded, so enabling it cannot reward existing runs.
ALTER TABLE public.trend_runs
    ADD COLUMN IF NOT EXISTS author_token_reward_tenths integer NOT NULL DEFAULT 0
        CHECK (author_token_reward_tenths >= 0);

ALTER TABLE public.trend_settings DROP CONSTRAINT IF EXISTS workshop_exclusive_author_rewards;
ALTER TABLE public.trend_settings ADD CONSTRAINT workshop_exclusive_author_rewards
    CHECK (config->'author_token_rewards_enabled' IS DISTINCT FROM 'true'::jsonb
        OR config->'rewards_enabled' IS DISTINCT FROM 'true'::jsonb);

CREATE TABLE IF NOT EXISTS public.workshop_author_token_balances (
    creator_id bigint PRIMARY KEY,
    -- A negative remainder offsets credits already issued for refunded jobs.
    pending_tenths bigint NOT NULL DEFAULT 0 CHECK (pending_tenths < 10)
);

CREATE TABLE IF NOT EXISTS public.workshop_author_token_rewards (
    run_id uuid PRIMARY KEY REFERENCES public.trend_runs(id),
    creator_id bigint NOT NULL,
    reward_tenths integer NOT NULL CHECK (reward_tenths > 0),
    credited_tokens bigint NOT NULL DEFAULT 0 CHECK (credited_tokens >= 0),
    reversed_at timestamptz
);

ALTER TABLE public.workshop_author_token_balances ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.workshop_author_token_rewards ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.workshop_author_token_balances, public.workshop_author_token_rewards FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.nabex_trend_snapshot_author_token_reward()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    NEW.author_token_reward_tenths := 0;
    IF NOT NEW.is_test
        AND EXISTS (
            SELECT 1 FROM public.trend_settings
            WHERE singleton
                AND config->'author_token_rewards_enabled' = 'true'::jsonb
                AND config->'rewards_enabled' IS DISTINCT FROM 'true'::jsonb
        )
        AND public.nabex_trend_canonical_user(NEW.buyer_user_id) <>
            public.nabex_trend_canonical_user(NEW.creator_id)
    THEN
        -- A purchase for N whole tokens earns N tenths of a token.
        NEW.author_token_reward_tenths := NEW.total_tokens;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.nabex_trend_apply_author_token_reward()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    reward public.workshop_author_token_rewards%ROWTYPE;
    pending bigint;
    credit bigint;
    recipient bigint;
BEGIN
    IF NEW.status = 'completed' AND NEW.author_token_reward_tenths > 0 THEN
        recipient := public.nabex_trend_canonical_user(NEW.creator_id);
        -- Account linking after purchase can make a prior buyer and creator the same user.
        IF recipient = public.nabex_trend_canonical_user(NEW.buyer_user_id) THEN
            RETURN NEW;
        END IF;
        INSERT INTO public.workshop_author_token_rewards(run_id, creator_id, reward_tenths)
        VALUES (NEW.id, NEW.creator_id, NEW.author_token_reward_tenths)
        ON CONFLICT (run_id) DO NOTHING
        RETURNING * INTO reward;
        IF NOT FOUND THEN
            RETURN NEW;
        END IF;

        INSERT INTO public.workshop_author_token_balances(creator_id)
        VALUES (reward.creator_id)
        ON CONFLICT (creator_id) DO NOTHING;
        SELECT pending_tenths INTO STRICT pending
        FROM public.workshop_author_token_balances
        WHERE creator_id = reward.creator_id
        FOR UPDATE;
        pending := pending + reward.reward_tenths;
        credit := greatest(pending, 0) / 10;
        UPDATE public.workshop_author_token_balances
        SET pending_tenths = pending - credit * 10
        WHERE creator_id = reward.creator_id;

        IF credit > 0 THEN
            INSERT INTO public.bot_user_balance(telegram_user_id, balance_tokens, updated_at)
            VALUES (recipient, credit, now())
            ON CONFLICT (telegram_user_id) DO UPDATE
            SET balance_tokens = public.bot_user_balance.balance_tokens + EXCLUDED.balance_tokens,
                updated_at = now();
            INSERT INTO public.bot_balance_ledger(id, telegram_user_id, delta_tokens, reason, ref_id, meta)
            VALUES (gen_random_uuid(), recipient, credit, 'trend_author_token_reward', NEW.id,
                jsonb_build_object('source', 'trend_marketplace', 'trend_run_id', NEW.id,
                    'trend_id', NEW.trend_id, 'reward_tenths', reward.reward_tenths));
            UPDATE public.workshop_author_token_rewards SET credited_tokens = credit WHERE run_id = NEW.id;
        END IF;
    ELSIF NEW.status IN ('refunded', 'cancelled') THEN
        UPDATE public.workshop_author_token_rewards SET reversed_at = now()
        WHERE run_id = NEW.id AND reversed_at IS NULL
        RETURNING * INTO reward;
        IF FOUND THEN
            UPDATE public.workshop_author_token_balances
            SET pending_tenths = pending_tenths - reward.reward_tenths
            WHERE creator_id = reward.creator_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.nabex_trend_snapshot_author_token_reward() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.nabex_trend_apply_author_token_reward() FROM PUBLIC, anon, authenticated, service_role;

DROP TRIGGER IF EXISTS workshop_snapshot_author_token_reward ON public.trend_runs;
CREATE TRIGGER workshop_snapshot_author_token_reward
    BEFORE INSERT ON public.trend_runs
    FOR EACH ROW EXECUTE FUNCTION public.nabex_trend_snapshot_author_token_reward();

DROP TRIGGER IF EXISTS workshop_apply_author_token_reward ON public.trend_runs;
CREATE TRIGGER workshop_apply_author_token_reward
    AFTER UPDATE OF status ON public.trend_runs
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION public.nabex_trend_apply_author_token_reward();

COMMIT;
