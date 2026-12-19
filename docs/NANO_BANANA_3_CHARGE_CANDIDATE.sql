-- Manual candidate only. Requires the audited RPC and existing restricted grants.
BEGIN;
SET LOCAL lock_timeout = '3s';
DO $guard$
DECLARE
    rpc regprocedure := 'public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure;
BEGIN
    IF md5(regexp_replace(btrim(replace(pg_get_functiondef(rpc), chr(13), ''), E'\n '), E'\n+', E'\n', 'g')) NOT IN
       ('c4ddc70292934b48afc4d3cd2925529d', 'e6b2609ea28e3c76b378301c085c1b26') THEN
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
    v_existing_count integer;
    v_existing_found boolean;
begin
    if p_telegram_user_id is null or p_telegram_user_id <= 0 then
        raise exception 'WAN3_INVALID_USER_ID' using errcode = '22023';
    end if;
    if p_amount is null or p_amount <= 0 then
        raise exception 'WAN3_INVALID_AMOUNT' using errcode = '22023';
    end if;
    if p_reason is null or p_reason not in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo') then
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

    if p_reason = 'kling3_kie_create' and (
        p_meta->>'provider' is distinct from 'kie'
        or p_meta->>'model' is distinct from 'Kling 3.0 - New'
        or p_meta->>'origin' is distinct from 'telegram'
        or coalesce(p_meta->>'mode', '') not in ('text_to_video', 'image_to_video', 'multi_shot')
        or coalesce(p_meta->>'kie_mode', '') not in ('std', 'pro', '4K')
        or coalesce(p_meta->>'duration', '') !~ '^[1-9][0-9]*$'
        or coalesce(p_meta->>'wan3_job_id', '') = ''
        or coalesce(p_meta->>'wan3_queue_name', '') = ''
        or p_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'
        or coalesce(p_meta->>'wan3_refund_tokens', '') !~ '^[1-9][0-9]*$'
    ) then
        raise exception 'KLING3_INVALID_METADATA' using errcode = '22023';
    end if;

    if p_reason = 'kling3_turbo_create' and (
        p_meta->>'provider' is distinct from 'kie'
        or p_meta->>'model' is distinct from 'Kling 3.0 Turbo'
        or p_meta->>'provider_model' is distinct from 'kling-3.0-turbo'
        or p_meta->>'origin' is distinct from 'telegram'
        or coalesce(p_meta->>'mode', '') not in ('text_to_video', 'image_to_video')
        or coalesce(p_meta->>'duration', '') !~ '^[1-9][0-9]*    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;
    v_existing_found := FOUND;

    if p_reason in ('kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo') then
        select count(*) into v_existing_count
          from public.bot_balance_ledger l
         where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
           and l.ref_id = p_ref_id;
        if v_existing_count > 1 then
            raise exception 'KLING3_IDEMPOTENCY_SOURCE_CONFLICT' using errcode = '23505';
        end if;
    end if;

    if v_existing_found then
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
           or (p_reason = 'kling3_kie_create' and (
               v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'Kling 3.0 - New'
               or v_existing_meta->>'origin' is distinct from 'telegram'
               or v_existing_meta->>'mode' is distinct from p_meta->>'mode'
               or v_existing_meta->>'kie_mode' is distinct from p_meta->>'kie_mode'
               or v_existing_meta->>'duration' is distinct from p_meta->>'duration'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
           ))
           or (p_reason = 'workspace_topaz_photo' and (
               v_existing_meta->>'origin' is distinct from 'workspace_image'
               or v_existing_meta->>'provider' is distinct from 'topaz_photo'
               or v_existing_meta->>'model' is distinct from p_meta->>'model'
               or v_existing_meta->>'preset_slug' is distinct from p_meta->>'preset_slug'
               or v_existing_meta->>'generation_id' is distinct from p_meta->>'generation_id'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'workspace_topaz_photo_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
           ))
           or (p_reason = 'kling3_turbo_create' and (
               v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'Kling 3.0 Turbo'
               or v_existing_meta->>'provider_model' is distinct from 'kling-3.0-turbo'
               or v_existing_meta->>'origin' is distinct from 'telegram'
               or v_existing_meta->>'mode' is distinct from p_meta->>'mode'
               or v_existing_meta->>'duration' is distinct from p_meta->>'duration'
               or v_existing_meta->>'resolution' is distinct from p_meta->>'resolution'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'kling3_turbo_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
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

        or coalesce(p_meta->>'resolution', '') not in ('720p', '1080p')
        or coalesce(p_meta->>'wan3_job_id', '') = ''
        or coalesce(p_meta->>'wan3_queue_name', '') = ''
        or p_meta->>'wan3_refund_reason' is distinct from 'kling3_turbo_refund'
        or coalesce(p_meta->>'wan3_refund_tokens', '') !~ '^[1-9][0-9]*    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;
    v_existing_found := FOUND;

    if p_reason = 'kling3_kie_create' then
        select count(*) into v_existing_count
          from public.bot_balance_ledger l
         where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
           and l.ref_id = p_ref_id;
        if v_existing_count > 1 then
            raise exception 'KLING3_IDEMPOTENCY_SOURCE_CONFLICT' using errcode = '23505';
        end if;
    end if;

    if v_existing_found then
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
           or (p_reason = 'kling3_kie_create' and (
               v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'Kling 3.0 - New'
               or v_existing_meta->>'origin' is distinct from 'telegram'
               or v_existing_meta->>'mode' is distinct from p_meta->>'mode'
               or v_existing_meta->>'kie_mode' is distinct from p_meta->>'kie_mode'
               or v_existing_meta->>'duration' is distinct from p_meta->>'duration'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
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

    ) then
        raise exception 'KLING3_TURBO_INVALID_METADATA' using errcode = '22023';
    end if;

    if p_reason = 'workspace_topaz_photo' and (
        p_meta->>'origin' is distinct from 'workspace_image'
        or p_meta->>'provider' is distinct from 'topaz_photo'
        or coalesce(p_meta->>'model', '') = ''
        or coalesce(p_meta->>'preset_slug', '') = ''
        or coalesce(p_meta->>'generation_id', '') = ''
        or coalesce(p_meta->>'wan3_job_id', '') = ''
        or coalesce(p_meta->>'wan3_queue_name', '') = ''
        or p_meta->>'wan3_refund_reason' is distinct from 'workspace_topaz_photo_refund'
        or coalesce(p_meta->>'wan3_refund_tokens', '') !~ '^[1-9][0-9]*    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;
    v_existing_found := FOUND;

    if p_reason = 'kling3_kie_create' then
        select count(*) into v_existing_count
          from public.bot_balance_ledger l
         where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
           and l.ref_id = p_ref_id;
        if v_existing_count > 1 then
            raise exception 'KLING3_IDEMPOTENCY_SOURCE_CONFLICT' using errcode = '23505';
        end if;
    end if;

    if v_existing_found then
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
           or (p_reason = 'kling3_kie_create' and (
               v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'Kling 3.0 - New'
               or v_existing_meta->>'origin' is distinct from 'telegram'
               or v_existing_meta->>'mode' is distinct from p_meta->>'mode'
               or v_existing_meta->>'kie_mode' is distinct from p_meta->>'kie_mode'
               or v_existing_meta->>'duration' is distinct from p_meta->>'duration'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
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

    ) then
        raise exception 'TOPAZ_INVALID_METADATA' using errcode = '22023';
    end if;

    -- Keep the original advisory-lock namespace so calls already deployed for
    -- Wan 3.0 and new Seedance 2.5 calls serialize on the same ref boundary.
    perform pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    -- A retry after a lost HTTP response returns the committed debit.  A reused
    -- ref_id with another provider/reason is rejected instead of charged again.
    select l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      into v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      from public.bot_balance_ledger l
     where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
       and l.ref_id = p_ref_id
     order by l.created_at asc nulls last, l.id asc
     limit 1;
    v_existing_found := FOUND;

    if p_reason = 'kling3_kie_create' then
        select count(*) into v_existing_count
          from public.bot_balance_ledger l
         where l.reason in ('wan3_video', 'seedance25_video', 'nano_banana_3', 'kling3_kie_create', 'kling3_turbo_create', 'workspace_topaz_photo')
           and l.ref_id = p_ref_id;
        if v_existing_count > 1 then
            raise exception 'KLING3_IDEMPOTENCY_SOURCE_CONFLICT' using errcode = '23505';
        end if;
    end if;

    if v_existing_found then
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
           or (p_reason = 'kling3_kie_create' and (
               v_existing_meta->>'provider' is distinct from 'kie'
               or v_existing_meta->>'model' is distinct from 'Kling 3.0 - New'
               or v_existing_meta->>'origin' is distinct from 'telegram'
               or v_existing_meta->>'mode' is distinct from p_meta->>'mode'
               or v_existing_meta->>'kie_mode' is distinct from p_meta->>'kie_mode'
               or v_existing_meta->>'duration' is distinct from p_meta->>'duration'
               or v_existing_meta->>'wan3_job_id' is distinct from p_meta->>'wan3_job_id'
               or v_existing_meta->>'wan3_queue_name' is distinct from p_meta->>'wan3_queue_name'
               or v_existing_meta->>'wan3_refund_reason' is distinct from 'kling3_kie_refund'
               or v_existing_meta->>'wan3_refund_tokens' is distinct from p_meta->>'wan3_refund_tokens'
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
