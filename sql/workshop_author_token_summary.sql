BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE INDEX IF NOT EXISTS workshop_author_token_rewards_creator_idx
    ON public.workshop_author_token_rewards (creator_id);

CREATE OR REPLACE FUNCTION public.nabex_trend_author_token_summary(p_user_id bigint)
RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH owner AS (
        SELECT public.nabex_trend_canonical_user(p_user_id) AS id
        WHERE p_user_id > 0
    ), creator_ids AS (
        SELECT id FROM owner
        UNION
        SELECT account.telegram_user_id
        FROM owner
        JOIN public.workspace_accounts AS account ON account.id = owner.id
        WHERE account.telegram_user_id > 0
            AND public.nabex_trend_canonical_user(account.telegram_user_id) = owner.id
    )
    SELECT jsonb_build_object(
        'credited_tokens', coalesce((
            SELECT sum(reward.credited_tokens)
            FROM public.workshop_author_token_rewards AS reward
            JOIN creator_ids ON creator_ids.id = reward.creator_id
        ), 0),
        'pending_tenths', coalesce((
            SELECT sum(balance.pending_tenths)
            FROM public.workshop_author_token_balances AS balance
            JOIN creator_ids ON creator_ids.id = balance.creator_id
        ), 0)
    );
$$;

REVOKE ALL ON FUNCTION public.nabex_trend_author_token_summary(bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_trend_author_token_summary(bigint) TO service_role;

COMMIT;
