-- Disposable CI cluster only. RPC definitions from SQL Editor export 533.
CREATE ROLE anon;
CREATE ROLE authenticated;
CREATE ROLE service_role;
CREATE TABLE public.bot_user_balance (
    telegram_user_id bigint PRIMARY KEY,
    balance_tokens bigint,
    updated_at timestamptz
);
CREATE TABLE public.bot_balance_ledger (
    id uuid PRIMARY KEY,
    telegram_user_id bigint,
    delta_tokens integer,
    reason text,
    ref_id uuid,
    meta jsonb,
    created_at timestamptz DEFAULT now()
);

CREATE OR REPLACE FUNCTION public.nabex_seedance25_refund_once(p_telegram_user_id bigint, p_amount integer, p_reason text, p_ref_id uuid, p_meta jsonb, p_ledger_id uuid)
 RETURNS boolean
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public'
AS $function$
declare
    v_lock_key bigint;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'invalid telegram_user_id';
    end if;
    if p_amount is null or p_amount <= 0 then
        raise exception 'refund amount must be positive';
    end if;
    if p_reason is null or btrim(p_reason) = '' then
        raise exception 'refund reason is required';
    end if;
    if p_ref_id is null then
        raise exception 'refund ref_id is required';
    end if;
    if p_ledger_id is null then
        raise exception 'ledger id is required';
    end if;

    -- Serialize concurrent retries of the same refund without changing the
    -- schema or adding a global unique index that could affect other generators.
    v_lock_key := hashtextextended(
        p_telegram_user_id::text || ':' || p_reason || ':' || p_ref_id::text,
        0
    );
    perform pg_advisory_xact_lock(v_lock_key);

    if exists (
        select 1
        from public.bot_balance_ledger
        where reason = p_reason
          and ref_id = p_ref_id
        limit 1
    ) then
        return false;
    end if;

    insert into public.bot_user_balance (telegram_user_id, balance_tokens, updated_at)
    values (p_telegram_user_id, p_amount, now())
    on conflict (telegram_user_id) do update
    set balance_tokens = coalesce(public.bot_user_balance.balance_tokens, 0) + excluded.balance_tokens,
        updated_at = now();

    insert into public.bot_balance_ledger (
        id,
        telegram_user_id,
        delta_tokens,
        reason,
        ref_id,
        meta
    ) values (
        p_ledger_id,
        p_telegram_user_id,
        p_amount,
        p_reason,
        p_ref_id,
        coalesce(p_meta, '{}'::jsonb)
    );

    return true;
end;
$function$;
CREATE OR REPLACE FUNCTION public.nabex_wan3_charge_once(p_telegram_user_id bigint, p_amount integer, p_reason text, p_ref_id uuid, p_meta jsonb, p_ledger_id uuid)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare
    v_balance bigint;
    v_existing_id uuid;
    v_existing_user bigint;
    v_existing_delta integer;
    v_existing_reason text;
    v_meta jsonb;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'WAN3_INVALID_USER_ID' using errcode = '22023';
    end if;
    if p_amount is null or p_amount <= 0 then
        raise exception 'WAN3_INVALID_AMOUNT' using errcode = '22023';
    end if;
    if p_reason is null or p_reason not in ('wan3_video', 'seedance25_video') then
        raise exception 'WAN3_INVALID_REASON:%', coalesce(p_reason, '<null>') using errcode = '22023';
    end if;
    if p_ref_id is null then
        raise exception 'WAN3_REF_ID_REQUIRED' using errcode = '22023';
    end if;
    if p_ledger_id is null then
        raise exception 'WAN3_LEDGER_ID_REQUIRED' using errcode = '22023';
    end if;

    -- Keep the original advisory-lock namespace so calls already deployed for
    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;

    if found then
        if v_existing_reason is distinct from p_reason
           or v_existing_user <> p_telegram_user_id
           or v_existing_delta <> -p_amount then
            raise exception 'WAN3_IDEMPOTENCY_CONFLICT' using errcode = '23505';
        end if;
        select coalesce(b.balance_tokens, 0)
          into v_balance
          from public.bot_user_balance b
         where b.telegram_user_id = p_telegram_user_id
         limit 1;
        return jsonb_build_object(
            'ok', true,
            'charged', false,
            'already_charged', true,
            'ledger_id', v_existing_id,
            'telegram_user_id', p_telegram_user_id,
            'balance_tokens', coalesce(v_balance, 0)
        );
    end if;

    insert into public.bot_user_balance (telegram_user_id, balance_tokens, updated_at)
    values (p_telegram_user_id, 0, now())
    on conflict (telegram_user_id) do nothing;

    -- The same balance-row lock serializes Wan, Seedance and other concurrent
    -- balance changes that use this row-locking boundary.
    select coalesce(b.balance_tokens, 0)
      into v_balance
      from public.bot_user_balance b
     where b.telegram_user_id = p_telegram_user_id
     for update;

    if not found then
        raise exception 'WAN3_BALANCE_ROW_MISSING' using errcode = 'P0001';
    end if;

    if v_balance < p_amount then
        if p_reason = 'seedance25_video' then
            raise exception 'SEEDANCE25_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount using errcode = 'P0001';
        end if;
        raise exception 'WAN3_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount using errcode = 'P0001';
    end if;

    if p_reason = 'seedance25_video' then
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object(
                'seedance25_recovery_open', true,
                'seedance25_atomic_charge_v8', true
            );
    else
        -- Preserve the exact Wan 3.0 recovery markers used by existing code.
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object(
                'wan3_recovery_open', true,
                'wan3_atomic_charge_v5', true
            );
    end if;

    update public.bot_user_balance
       set balance_tokens = v_balance - p_amount,
           updated_at = now()
     where telegram_user_id = p_telegram_user_id;

    -- PostgreSQL rolls the balance update back if the ledger insert fails.
    insert into public.bot_balance_ledger (
        id,
        telegram_user_id,
        delta_tokens,
        reason,
        ref_id,
        meta
    ) values (
        p_ledger_id,
        p_telegram_user_id,
        -p_amount,
        p_reason,
        p_ref_id,
        v_meta
    );

    return jsonb_build_object(
        'ok', true,
        'charged', true,
        'already_charged', false,
        'ledger_id', p_ledger_id,
        'telegram_user_id', p_telegram_user_id,
        'balance_tokens', v_balance - p_amount
    );
end;
$function$;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO service_role;
INSERT INTO public.bot_user_balance VALUES (1, 100, now());
