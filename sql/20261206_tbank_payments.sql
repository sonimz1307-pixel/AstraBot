begin;

create table if not exists public.nabex_tbank_orders (
    id uuid primary key,
    terminal_key text not null,
    bank_payment_id text not null,
    user_id bigint not null check (user_id > 0),
    amount_kopecks bigint not null check (amount_kopecks > 0),
    tokens integer not null check (tokens > 0),
    plan_code text,
    duration_days integer,
    state text not null default 'pending' check (state in ('pending', 'applied', 'canceled')),
    next_check_at timestamptz default (now() + interval '2 minutes'),
    created_at timestamptz not null default now(),
    applied_at timestamptz,
    unique (terminal_key, bank_payment_id),
    check ((plan_code is null and duration_days is null) or
           (plan_code is not null and plan_code in ('spark','pulse','nexus')
            and duration_days is not null and duration_days between 1 and 3660))
);
create index if not exists nabex_tbank_orders_due on public.nabex_tbank_orders (next_check_at)
    where next_check_at is not null;
alter table public.nabex_tbank_orders enable row level security;
revoke all on public.nabex_tbank_orders from public, anon, authenticated;
grant select, insert, update on public.nabex_tbank_orders to service_role;

-- Called by the server after checking GetState. Credit, tariff and order marker
-- commit together, including when a webhook races the browser or a recovery poll.
create or replace function public.nabex_apply_tbank_order(
    p_order_id uuid, p_terminal_key text, p_bank_payment_id text, p_amount_kopecks bigint
) returns jsonb language plpgsql security invoker set search_path = pg_catalog, public as $$
declare
    sale public.nabex_tbank_orders%rowtype;
    stamp timestamptz := now();
    info jsonb;
    credit jsonb;
    previous_end timestamptz;
begin
    select * into strict sale from public.nabex_tbank_orders where id = p_order_id for update;
    if (sale.terminal_key, sale.bank_payment_id, sale.amount_kopecks)
        is distinct from (p_terminal_key, p_bank_payment_id, p_amount_kopecks) then
        raise exception 'T-Bank payment proof does not match the order';
    end if;
    if sale.state = 'applied' then
        return jsonb_build_object('ok', true, 'newly_applied', false);
    end if;
    info := jsonb_build_object('provider','tbank', 'payment_id',sale.bank_payment_id,
                               'order_id',sale.id, 'amount_rub',sale.amount_kopecks / 100.0);
    insert into public.bot_user_balance (telegram_user_id, updated_at) values (sale.user_id, stamp)
        on conflict (telegram_user_id) do nothing;
    credit := public.nabex_balance_change(
        p_user_id => sale.user_id, p_delta => sale.tokens,
        p_reason => case when sale.plan_code is null then 'tbank_topup' else 'tbank_subscription' end,
        p_ref_id => sale.id, p_meta => info, p_ledger_id => gen_random_uuid());
    if (credit->>'ok')::boolean is distinct from true then
        raise exception 'Balance change failed';
    end if;

    if sale.plan_code is not null then
        -- Two independently paid purchases of the same tariff retain both terms.
        select max(expires_at) into previous_end from public.user_subscriptions
          where user_id = sale.user_id and status = 'active' and plan_code = sale.plan_code;
        update public.user_subscriptions set status = 'replaced', updated_at = stamp
          where user_id = sale.user_id and status = 'active';
        insert into public.user_subscriptions
          (user_id, plan_code, status, starts_at, expires_at, source, payment_id, meta, created_at, updated_at)
          values (sale.user_id, sale.plan_code, 'active', stamp,
                  greatest(stamp, previous_end) + make_interval(days => sale.duration_days),
                  'tbank', sale.id::text, info, stamp, stamp);
        insert into public.subscription_events
          (user_id, plan_code, event_type, source, payment_id, meta, created_at)
          values (sale.user_id, sale.plan_code, 'plan_purchased', 'tbank', sale.id::text, info, stamp);
    end if;

    -- A due applied order means that partner accounting still needs delivery.
    update public.nabex_tbank_orders set state = 'applied', applied_at = stamp, next_check_at = stamp
     where id = sale.id;
    return jsonb_build_object('ok', true, 'newly_applied', true);
end;
$$;
revoke all on function public.nabex_apply_tbank_order(uuid,text,text,bigint) from public, anon, authenticated;
grant execute on function public.nabex_apply_tbank_order(uuid,text,text,bigint) to service_role;
notify pgrst, 'reload schema';
commit;
