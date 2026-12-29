create role anon;
create role authenticated;
create role service_role bypassrls;

create table public.workspace_accounts (
    id bigint primary key,
    telegram_user_id bigint unique
);

create table public.test_balance (
    user_id bigint primary key,
    tokens integer check (tokens >= 0)
);

create table public.test_ledger (
    id uuid primary key,
    user_id bigint,
    ref uuid,
    reason text,
    delta integer,
    meta jsonb,
    unique (user_id, reason, ref)
);

create function public.nabex_balance_change(
    p_user_id bigint, p_delta integer, p_reason text, p_ref_id uuid, p_meta jsonb, p_ledger_id uuid
) returns jsonb language plpgsql as $$
begin
    update public.test_balance set tokens = tokens + p_delta
        where user_id = p_user_id and tokens + p_delta >= 0;
    if not found then
        return '{"ok":false}';
    end if;
    insert into public.test_ledger values (p_ledger_id, p_user_id, p_ref_id, p_reason, p_delta, p_meta);
    return '{"ok":true}';
end;
$$;
