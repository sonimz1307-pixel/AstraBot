CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.bot_balance_ledger (
    id uuid PRIMARY KEY, telegram_user_id bigint, delta_tokens integer,
    reason text, ref_id uuid, meta jsonb
);
CREATE TABLE public.bot_user_balance (
    telegram_user_id bigint PRIMARY KEY, balance_tokens bigint, updated_at timestamptz
);
CREATE TABLE public.workspace_video_generations (id uuid PRIMARY KEY, model text, provider text);
