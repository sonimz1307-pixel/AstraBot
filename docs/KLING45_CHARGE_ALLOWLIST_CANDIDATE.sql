-- Manual candidate only. Requires the audited RPC and existing restricted grants.
BEGIN;
SET LOCAL lock_timeout = '3s';
DO $guard$
DECLARE
    rpc regprocedure := 'public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_proc p WHERE p.oid = rpc
        AND p.prosecdef AND p.prorettype = 'jsonb'::regtype
        AND p.proconfig = ARRAY['search_path=public, pg_temp']
        AND md5(p.prosrc) IN (
            'a3d56ca20c6f38cb6d31547db0be06bc', -- audited working RPC
            '520c240f5ae72b6a2eff4ec54f9ff59d'  -- equivalent disposable fixture
        )
    ) THEN
        RAISE EXCEPTION 'Unexpected charge definition. Review the current RPC before applying.';
    END IF;
    IF has_function_privilege('anon', rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'Unexpected charge permissions';
    END IF;
END;
$guard$;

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
    v_existing_meta jsonb;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'WAN3_INVALID_USER_ID' using errcode = '22023';
    end if;
    if p_amount is null or p_amount <= 0 then
        raise exception 'WAN3_INVALID_AMOUNT' using errcode = '22023';
    end if;
    if p_reason is null or p_reason not in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'happywan_video', 'kling45_video') then
        raise exception 'WAN3_INVALID_REASON:%', coalesce(p_reason, '<null>') using errcode = '22023';
    end if;
    if p_ref_id is null then
        raise exception 'WAN3_REF_ID_REQUIRED' using errcode = '22023';
    end if;
    if p_ledger_id is null then
        raise exception 'WAN3_LEDGER_ID_REQUIRED' using errcode = '22023';
    end if;

    if p_reason = 'nano_banana_3' and (
        p_meta->>'provider' is distinct from 'kie'
        or p_meta->>'model' is distinct from 'nano-banana-3'
        or p_meta->>'origin' is distinct from 'workspace_image'
        or coalesce(p_meta->>'resolution', '') not in ('1K', '2K', '4K', '8K')
        or coalesce(p_meta->>'request_fingerprint', '') !~ '^[0-9a-f]{64}$'
    ) then
        raise exception 'NB3_INVALID_METADATA' using errcode = '22023';
    end if;

    if p_reason = 'happywan_video' and (
        p_meta->>'provider' is distinct from 'kie'
        or (p_meta->>'model' is distinct from 'happywan/video' and p_meta->>'model' is distinct from 'happywan/video-prime')
        or coalesce(p_meta->>'origin', '') not in ('workspace_video', 'telegram_video')
        or coalesce(p_meta->>'resolution', '') not in ('480P', '720P', '1080P')
        or coalesce(p_meta->>'request_fingerprint', '') !~ '^[0-9a-f]{64}$'
    ) then
        raise exception 'HAPPYWAN_INVALID_METADATA' using errcode = '22023';
    end if;

    -- Keep the original advisory-lock namespace so calls already deployed for
    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'happywan_video', 'kling45_video')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;

    if found then
        if v_existing_reason is distinct from p_reason
           or v_existing_user <> p_telegram_user_id
           or v_existing_delta <> -p_amount
           or (p_reason = 'nano_banana_3' and (
               v_existing_meta->>'request_fingerprint' is distinct from p_meta->>'request_fingerprint'
               or v_existing_meta->>'resolution' is distinct from p_meta->>'resolution'
               or v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'nano-banana-3'
               or v_existing_meta->>'origin' is distinct from 'workspace_image'
           ))
           or (p_reason = 'happywan_video' and (
               v_existing_meta->>'request_fingerprint' is distinct from p_meta->>'request_fingerprint'
               or v_existing_meta->>'resolution' is distinct from p_meta->>'resolution'
               or v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from p_meta->>'model'
               or v_existing_meta->>'origin' is distinct from p_meta->>'origin'
           )) then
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
        elsif p_reason = 'happywan_video' then
            raise exception 'HAPPYWAN_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount using errcode = 'P0001';
        elsif p_reason = 'kling45_video' then
            raise exception 'KLING45_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount using errcode = 'P0001';
        end if;
        raise exception 'WAN3_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount using errcode = 'P0001';
    end if;

    if p_reason = 'nano_banana_3' then
        v_meta := p_meta;
    elsif p_reason = 'seedance25_video' then
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object(
                'seedance25_recovery_open', true,
                'seedance25_atomic_charge_v8', true
            );
    elsif p_reason = 'happywan_video' then
        v_meta := coalesce(p_meta, '{}'::jsonb) || jsonb_build_object(
            'happywan_recovery_open', true, 'happywan_atomic_charge_v1', true
        );
    elsif p_reason = 'kling45_video' then
        IF p_meta->>'provider_kind' IS DISTINCT FROM 'kling45' THEN
            RAISE EXCEPTION 'KLING45_INVALID_METADATA' USING ERRCODE = '22023';
        END IF;
        v_meta := coalesce(p_meta, '{}'::jsonb) || jsonb_build_object('kling45_atomic_charge_v1', true);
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
COMMIT;
