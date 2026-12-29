-- Isolated staging migration. Apply only to a database with the NABEX balance RPC.
begin;

create schema nbp_pricing;
revoke all on schema nbp_pricing from public;

create table nbp_pricing.packs (
    order_id uuid primary key,
    user_id bigint not null check (user_id > 0),
    bank_payment_id text not null unique check (btrim(bank_payment_id) <> ''),
    confirmed_at timestamptz not null default now(),
    refunded_at timestamptz,
    used_images integer not null default 0 check (used_images between 0 and 10)
);

create index on nbp_pricing.packs (user_id, confirmed_at, order_id)
    where refunded_at is null;

create table nbp_pricing.remainders (
    user_id bigint primary key,
    tenths integer not null default 0 check (tenths between 0 and 9)
);

create table nbp_pricing.charges (
    request_id uuid primary key,
    user_id bigint not null check (user_id > 0),
    resolution text not null check (resolution in ('1K', '2K')),
    pack_id uuid references nbp_pricing.packs,
    charged_at timestamptz not null default now(),
    claimed_at timestamptz,
    refunded_at timestamptz,
    check ((resolution = '1K') = (pack_id is not null))
);

-- Only call after validating the amount, terminal and payment state with T-Bank.
create function public.nabex_nbp_confirm_pack(
    p_order_id uuid, p_user_id bigint, p_bank_payment_id text, p_amount_kopecks bigint
) returns boolean
language plpgsql security definer set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    pack nbp_pricing.packs%rowtype;
begin
    if p_amount_kopecks is distinct from 4970 then
        raise exception 'NBP_PACK_AMOUNT_MISMATCH';
    end if;
    insert into nbp_pricing.packs (order_id, user_id, bank_payment_id)
        values (p_order_id, p_user_id, p_bank_payment_id)
        on conflict (order_id) do nothing;
    if found then
        return true;
    end if;

    select * into strict pack from nbp_pricing.packs where order_id = p_order_id;
    if (pack.user_id, pack.bank_payment_id) is distinct from (p_user_id, p_bank_payment_id) then
        raise exception 'NBP_PACK_PAYMENT_CONFLICT';
    end if;
    return false;
end;
$$;

create function public.nabex_nbp_cancel_pack(
    p_order_id uuid, p_user_id bigint, p_bank_payment_id text, p_amount_kopecks bigint
) returns boolean
language plpgsql security definer set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    pack nbp_pricing.packs%rowtype;
begin
    if p_amount_kopecks is distinct from 4970 then
        raise exception 'NBP_PACK_REQUIRES_CONFIRMED_FULL_REFUND';
    end if;
    select * into strict pack from nbp_pricing.packs where order_id = p_order_id for update;
    if (pack.user_id, pack.bank_payment_id) is distinct from (p_user_id, p_bank_payment_id) then
        raise exception 'NBP_PACK_PAYMENT_CONFLICT';
    end if;
    if pack.refunded_at is not null then
        return false;
    end if;
    update nbp_pricing.packs set refunded_at = now() where order_id = p_order_id;
    return true;
end;
$$;

-- The ordinary balance keeps whole tokens. Only this model can spend the remainder.
create function nbp_pricing.change_tenths(
    p_user_id bigint, p_request_id uuid, p_delta integer
) returns void
language plpgsql set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    target_user_id bigint;
    telegram_alias bigint;
    total integer;
    whole_delta integer;
    outcome jsonb;
begin
    -- Follow the same account precedence as the ordinary wallet. Read the
    -- link in the transaction so a refund can follow a debit made before linking.
    select id, telegram_user_id into target_user_id, telegram_alias
        from public.workspace_accounts
        where id = p_user_id or telegram_user_id = p_user_id
        order by (id = p_user_id) desc, id limit 1 for share;
    target_user_id := coalesce(target_user_id, p_user_id);
    if telegram_alias is not null then
        if (select count(*) from public.workspace_accounts where telegram_user_id = telegram_alias) <> 1 then
            raise exception 'NBP_ACCOUNT_LINK_CONFLICT';
        end if;
        if exists (select 1 from public.workspace_accounts where id = telegram_alias) then
            telegram_alias := null;
        end if;
    end if;

    insert into nbp_pricing.remainders (user_id)
        select uid from unnest(array[target_user_id, telegram_alias]) as ids(uid)
        where uid is not null order by uid on conflict (user_id) do nothing;
    -- Both channels lock the same rows in the same order.
    perform 1 from nbp_pricing.remainders where user_id in (target_user_id, telegram_alias)
        order by user_id for update;
    select sum(tenths)::integer + p_delta into total from nbp_pricing.remainders
        where user_id in (target_user_id, telegram_alias);
    whole_delta := floor(total::numeric / 10)::integer;
    if whole_delta <> 0 then
        outcome := public.nabex_balance_change(
            p_user_id => target_user_id, p_delta => whole_delta,
            p_reason => case when p_delta < 0 then 'nano_banana_pro_2k' else 'nano_banana_pro_2k_refund' end,
            p_ref_id => p_request_id, p_meta => jsonb_build_object('model', 'nano-banana-pro-new',
                'resolution', '2K', 'delta_tenths', p_delta, 'origin_user_id', p_user_id),
            p_ledger_id => gen_random_uuid()
        );
        if outcome->>'ok' is distinct from 'true' then
            raise exception 'NBP_TOKEN_BALANCE_CHANGE_REJECTED';
        end if;
    end if;

    update nbp_pricing.remainders set tenths =
        case when user_id = target_user_id then total - whole_delta * 10 else 0 end
        where user_id in (target_user_id, telegram_alias);
end;
$$;

-- The caller validates the ToAPIs route and passes the authenticated billing account.
create function public.nabex_nbp_charge(
    p_user_id bigint, p_request_id uuid, p_resolution text
) returns boolean
language plpgsql security definer set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    charge nbp_pricing.charges%rowtype;
    selected_pack uuid;
begin
    perform pg_advisory_xact_lock(hashtextextended('nbp-charge:' || p_request_id::text, 0));
    select * into charge from nbp_pricing.charges where request_id = p_request_id;
    if found then
        if (charge.user_id, charge.resolution) is distinct from (p_user_id, p_resolution)
            or charge.refunded_at is not null then
            raise exception 'NBP_CHARGE_CONFLICT';
        end if;
        return false;
    end if;

    case p_resolution
        when '1K' then
            select order_id into selected_pack from nbp_pricing.packs
                where user_id = p_user_id and refunded_at is null and used_images < 10
                order by confirmed_at, order_id limit 1 for update;
            if not found then
                raise exception 'NBP_NO_AVAILABLE_1K_IMAGE';
            end if;
            update nbp_pricing.packs set used_images = used_images + 1
                where order_id = selected_pack;
        when '2K' then
            perform nbp_pricing.change_tenths(p_user_id, p_request_id, -6);
        else
            raise exception 'NBP_PRICE_NOT_MANAGED_BY_THIS_RPC';
    end case;

    insert into nbp_pricing.charges (request_id, user_id, resolution, pack_id)
        values (p_request_id, p_user_id, p_resolution, selected_pack);
    return true;
end;
$$;

create function public.nabex_nbp_refund(
    p_user_id bigint, p_request_id uuid, p_unclaimed_only boolean default false
) returns boolean
language plpgsql security definer set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    charge nbp_pricing.charges%rowtype;
begin
    perform pg_advisory_xact_lock(hashtextextended('nbp-charge:' || p_request_id::text, 0));
    select * into strict charge from nbp_pricing.charges where request_id = p_request_id;
    if charge.user_id is distinct from p_user_id then
        raise exception 'NBP_REFUND_ACCOUNT_MISMATCH';
    end if;
    if charge.refunded_at is not null then
        return false;
    end if;
    if p_unclaimed_only and charge.claimed_at is not null then
        return false;
    end if;

    if charge.resolution = '1K' then
        update nbp_pricing.packs set used_images = used_images - 1
            where order_id = charge.pack_id;
    else
        perform nbp_pricing.change_tenths(p_user_id, p_request_id, 6);
    end if;

    update nbp_pricing.charges set refunded_at = now() where request_id = p_request_id;
    return true;
end;
$$;

create function public.nabex_nbp_claim(
    p_user_id bigint, p_request_id uuid, p_resolution text
) returns boolean
language plpgsql security definer set search_path = pg_catalog, nbp_pricing, public
as $$
declare
    charge nbp_pricing.charges%rowtype;
begin
    perform pg_advisory_xact_lock(hashtextextended('nbp-charge:' || p_request_id::text, 0));
    select * into charge from nbp_pricing.charges
        where request_id = p_request_id and user_id = p_user_id and resolution = p_resolution
          and claimed_at is null and refunded_at is null;
    if not found then
        return false;
    end if;
    if charge.pack_id is not null then
        perform 1 from nbp_pricing.packs where order_id = charge.pack_id and refunded_at is null for update;
        if not found then
            raise exception 'NBP_PACK_REVOKED';
        end if;
    end if;

    update nbp_pricing.charges set claimed_at = now() where request_id = p_request_id;
    return true;
end;
$$;

revoke all on function public.nabex_nbp_confirm_pack(uuid,bigint,text,bigint),
    public.nabex_nbp_cancel_pack(uuid,bigint,text,bigint),
    public.nabex_nbp_charge(bigint,uuid,text),
    public.nabex_nbp_refund(bigint,uuid,boolean), public.nabex_nbp_claim(bigint,uuid,text)
    from public, anon, authenticated;
grant execute on function public.nabex_nbp_confirm_pack(uuid,bigint,text,bigint),
    public.nabex_nbp_cancel_pack(uuid,bigint,text,bigint),
    public.nabex_nbp_charge(bigint,uuid,text),
    public.nabex_nbp_refund(bigint,uuid,boolean), public.nabex_nbp_claim(bigint,uuid,text)
    to service_role;

commit;
