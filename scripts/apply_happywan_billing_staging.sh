#!/usr/bin/env bash
# Apply only to the dedicated Timeweb staging host. Never run on production.
set -euo pipefail

if [[ "$(hostname -s)" != "nabex-supabase-stage" ]]; then
  echo "STOP: expected Timeweb host nabex-supabase-stage; no database changes made." >&2
  exit 2
fi
if [[ "$(id -u)" != "0" ]]; then
  echo "STOP: open the root console on nabex-supabase-stage; no database changes made." >&2
  exit 2
fi
if [[ "$(docker inspect --format '{{.State.Running}}' supabase-db 2>/dev/null || true)" != "true" ]]; then
  echo "STOP: staging container supabase-db is not running; no database changes made." >&2
  exit 2
fi

echo "Target verified: nabex-supabase-stage / supabase-db / postgres."
echo "The SQL checks the current function hash and grants, then runs a rollback-only charge/refund test."
docker exec -i -u postgres supabase-db psql -X -w -U supabase_admin -d postgres -v ON_ERROR_STOP=1 <<'HAPPYWAN_STAGING_SQL'
-- HappyWan atomic billing extension. STAGING ONLY.
-- Requires the exact audited Wan/Seedance/Nano Banana 3 charge RPC and the
-- existing generic atomic refund RPC. Any unexpected contract aborts the
-- transaction before the function is changed.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

DO $guard$
DECLARE
    charge_rpc regprocedure;
    refund_rpc regprocedure;
    refund_def text;
BEGIN
    IF current_database() <> 'postgres'
       OR to_regclass('public.bot_balance_ledger') IS NULL
       OR to_regclass('public.bot_user_balance') IS NULL THEN
        RAISE EXCEPTION 'HappyWan billing: expected NABEX staging billing database';
    END IF;

    SELECT to_regprocedure('public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)')
      INTO charge_rpc;
    SELECT to_regprocedure('public.nabex_seedance25_refund_once(bigint,integer,text,uuid,jsonb,uuid)')
      INTO refund_rpc;
    IF charge_rpc IS NULL OR refund_rpc IS NULL THEN
        RAISE EXCEPTION 'HappyWan billing: audited atomic charge/refund RPC is missing';
    END IF;

    IF md5(regexp_replace(btrim(replace(pg_get_functiondef(charge_rpc), chr(13), ''), E'\\n '), E'\\n+', E'\\n', 'g'))
       NOT IN ('c4ddc70292934b48afc4d3cd2925529d', 'e6b2609ea28e3c76b378301c085c1b26') THEN
        RAISE EXCEPTION 'HappyWan billing: charge RPC definition changed; review before migration';
    END IF;

    IF has_function_privilege('anon', charge_rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', charge_rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', charge_rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'HappyWan billing: unexpected charge RPC privileges';
    END IF;
    IF has_function_privilege('anon', refund_rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', refund_rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', refund_rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'HappyWan billing: unexpected refund RPC privileges';
    END IF;

    refund_def := pg_get_functiondef(refund_rpc);
    IF position('p_reason' in refund_def) = 0
       OR position('p_ref_id' in refund_def) = 0
       OR position('bot_balance_ledger' in refund_def) = 0
       OR position('bot_user_balance' in refund_def) = 0
       OR position('pg_advisory_xact_lock' in refund_def) = 0 THEN
        RAISE EXCEPTION 'HappyWan billing: refund RPC is not the expected generic atomic implementation';
    END IF;
END
$guard$;

CREATE OR REPLACE FUNCTION public.nabex_wan3_charge_once(
    p_telegram_user_id bigint,
    p_amount integer,
    p_reason text,
    p_ref_id uuid,
    p_meta jsonb,
    p_ledger_id uuid
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
    v_balance bigint;
    v_existing_id uuid;
    v_existing_user bigint;
    v_existing_delta integer;
    v_existing_reason text;
    v_meta jsonb;
    v_existing_meta jsonb;
BEGIN
    IF p_telegram_user_id IS NULL OR p_telegram_user_id <= 0 THEN
        RAISE EXCEPTION 'WAN3_INVALID_USER_ID' USING errcode = '22023';
    END IF;
    IF p_amount IS NULL OR p_amount <= 0 THEN
        RAISE EXCEPTION 'WAN3_INVALID_AMOUNT' USING errcode = '22023';
    END IF;
    IF p_reason IS NULL OR p_reason NOT IN ('wan3_video', 'seedance25_video', 'nano_banana_3', 'happywan_video') THEN
        RAISE EXCEPTION 'WAN3_INVALID_REASON:%', coalesce(p_reason, '<null>') USING errcode = '22023';
    END IF;
    IF p_ref_id IS NULL THEN
        RAISE EXCEPTION 'WAN3_REF_ID_REQUIRED' USING errcode = '22023';
    END IF;
    IF p_ledger_id IS NULL THEN
        RAISE EXCEPTION 'WAN3_LEDGER_ID_REQUIRED' USING errcode = '22023';
    END IF;

    IF p_reason = 'nano_banana_3' AND (
        p_meta->>'provider' IS DISTINCT FROM 'kie'
        OR p_meta->>'model' IS DISTINCT FROM 'nano-banana-3'
        OR p_meta->>'origin' IS DISTINCT FROM 'workspace_image'
        OR coalesce(p_meta->>'resolution', '') NOT IN ('1K', '2K', '4K', '8K')
        OR coalesce(p_meta->>'request_fingerprint', '') !~ '^[0-9a-f]{64}$'
    ) THEN
        RAISE EXCEPTION 'NB3_INVALID_METADATA' USING errcode = '22023';
    END IF;

    IF p_reason = 'happywan_video' AND (
        p_meta->>'provider' IS DISTINCT FROM 'kie'
        OR (p_meta->>'model' IS DISTINCT FROM 'happywan/video'
            AND p_meta->>'model' IS DISTINCT FROM 'happywan/video-prime')
        OR coalesce(p_meta->>'origin', '') NOT IN ('workspace_video', 'telegram_video')
        OR coalesce(p_meta->>'resolution', '') NOT IN ('480P', '720P', '1080P')
        OR coalesce(p_meta->>'request_fingerprint', '') !~ '^[0-9a-f]{64}$'
    ) THEN
        RAISE EXCEPTION 'HAPPYWAN_INVALID_METADATA' USING errcode = '22023';
    END IF;

    -- Preserve the original cross-model idempotency lock namespace.
    PERFORM pg_advisory_xact_lock(hashtextextended('nabex:wan3:ref:' || p_ref_id::text, 0));

    SELECT l.id, l.telegram_user_id, l.delta_tokens, l.reason, l.meta
      INTO v_existing_id, v_existing_user, v_existing_delta, v_existing_reason, v_existing_meta
      FROM public.bot_balance_ledger l
     WHERE l.reason IN ('wan3_video', 'seedance25_video', 'nano_banana_3', 'happywan_video')
       AND l.ref_id = p_ref_id
     ORDER BY l.created_at ASC NULLS LAST, l.id ASC
     LIMIT 1;

    IF FOUND THEN
        IF v_existing_reason IS DISTINCT FROM p_reason
           OR v_existing_user <> p_telegram_user_id
           OR v_existing_delta <> -p_amount
           OR (p_reason = 'nano_banana_3' AND (
               v_existing_meta->>'request_fingerprint' IS DISTINCT FROM p_meta->>'request_fingerprint'
               OR v_existing_meta->>'resolution' IS DISTINCT FROM p_meta->>'resolution'
               OR v_existing_meta->>'provider' IS DISTINCT FROM 'kie'
               OR v_existing_meta->>'model' IS DISTINCT FROM 'nano-banana-3'
               OR v_existing_meta->>'origin' IS DISTINCT FROM 'workspace_image'
           ))
           OR (p_reason = 'happywan_video' AND (
               v_existing_meta->>'request_fingerprint' IS DISTINCT FROM p_meta->>'request_fingerprint'
               OR v_existing_meta->>'resolution' IS DISTINCT FROM p_meta->>'resolution'
               OR v_existing_meta->>'provider' IS DISTINCT FROM 'kie'
               OR v_existing_meta->>'model' IS DISTINCT FROM p_meta->>'model'
               OR v_existing_meta->>'origin' IS DISTINCT FROM p_meta->>'origin'
           )) THEN
            RAISE EXCEPTION 'WAN3_IDEMPOTENCY_CONFLICT' USING errcode = '23505';
        END IF;

        SELECT coalesce(b.balance_tokens, 0)
          INTO v_balance
          FROM public.bot_user_balance b
         WHERE b.telegram_user_id = p_telegram_user_id
         LIMIT 1;
        RETURN jsonb_build_object(
            'ok', true, 'charged', false, 'already_charged', true,
            'ledger_id', v_existing_id,
            'telegram_user_id', p_telegram_user_id,
            'balance_tokens', coalesce(v_balance, 0)
        );
    END IF;

    INSERT INTO public.bot_user_balance (telegram_user_id, balance_tokens, updated_at)
    VALUES (p_telegram_user_id, 0, now())
    ON CONFLICT (telegram_user_id) DO NOTHING;

    SELECT coalesce(b.balance_tokens, 0)
      INTO v_balance
      FROM public.bot_user_balance b
     WHERE b.telegram_user_id = p_telegram_user_id
     FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'WAN3_BALANCE_ROW_MISSING' USING errcode = 'P0001';
    END IF;

    IF v_balance < p_amount THEN
        IF p_reason = 'seedance25_video' THEN
            RAISE EXCEPTION 'SEEDANCE25_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount USING errcode = 'P0001';
        ELSIF p_reason = 'happywan_video' THEN
            RAISE EXCEPTION 'HAPPYWAN_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount USING errcode = 'P0001';
        END IF;
        RAISE EXCEPTION 'WAN3_INSUFFICIENT_BALANCE:%:%', v_balance, p_amount USING errcode = 'P0001';
    END IF;

    IF p_reason = 'nano_banana_3' THEN
        v_meta := p_meta;
    ELSIF p_reason = 'seedance25_video' THEN
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object('seedance25_recovery_open', true, 'seedance25_atomic_charge_v8', true);
    ELSIF p_reason = 'happywan_video' THEN
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object('happywan_recovery_open', true, 'happywan_atomic_charge_v1', true);
    ELSE
        v_meta := coalesce(p_meta, '{}'::jsonb)
            || jsonb_build_object('wan3_recovery_open', true, 'wan3_atomic_charge_v5', true);
    END IF;

    UPDATE public.bot_user_balance
       SET balance_tokens = v_balance - p_amount, updated_at = now()
     WHERE telegram_user_id = p_telegram_user_id;

    INSERT INTO public.bot_balance_ledger (id, telegram_user_id, delta_tokens, reason, ref_id, meta)
    VALUES (p_ledger_id, p_telegram_user_id, -p_amount, p_reason, p_ref_id, v_meta);

    RETURN jsonb_build_object(
        'ok', true, 'charged', true, 'already_charged', false,
        'ledger_id', p_ledger_id,
        'telegram_user_id', p_telegram_user_id,
        'balance_tokens', v_balance - p_amount
    );
END;
$function$;

-- Re-assert the restricted RPC boundary after CREATE OR REPLACE.
REVOKE ALL ON FUNCTION public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid) FROM anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid) TO service_role;

DO $test$
DECLARE
    v_user_id bigint;
    v_balance_before bigint;
    v_balance_after bigint;
    v_updated_at_before timestamptz;
    v_ref uuid := gen_random_uuid();
    v_fingerprint text := repeat('a', 64);
    v_meta jsonb := jsonb_build_object(
        'provider', 'kie', 'model', 'happywan/video', 'resolution', '720P',
        'origin', 'workspace_video', 'request_fingerprint', repeat('a', 64)
    );
    v_charge_first jsonb;
    v_charge_repeat jsonb;
    v_refund_first jsonb;
    v_refund_repeat jsonb;
    v_refund_first_ok boolean;
    v_refund_repeat_ok boolean;
    v_charge_rows integer;
    v_refund_rows integer;
BEGIN
    BEGIN
        SELECT telegram_user_id, balance_tokens, updated_at
          INTO v_user_id, v_balance_before, v_updated_at_before
          FROM public.bot_user_balance
         WHERE balance_tokens >= 1
         ORDER BY balance_tokens DESC
         LIMIT 1
         FOR UPDATE SKIP LOCKED;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'No unlocked staging balance row available for reversible billing test';
        END IF;

        v_charge_first := public.nabex_wan3_charge_once(
            v_user_id, 1, 'happywan_video', v_ref, v_meta, gen_random_uuid()
        );
        v_charge_repeat := public.nabex_wan3_charge_once(
            v_user_id, 1, 'happywan_video', v_ref, v_meta, gen_random_uuid()
        );
        IF coalesce((v_charge_first->>'charged')::boolean, false) IS NOT TRUE
           OR coalesce((v_charge_repeat->>'already_charged')::boolean, false) IS NOT TRUE THEN
            RAISE EXCEPTION 'HappyWan duplicate charge test failed';
        END IF;

        BEGIN
            PERFORM public.nabex_wan3_charge_once(
                v_user_id, 1, 'happywan_video', v_ref,
                jsonb_set(v_meta, '{request_fingerprint}', to_jsonb(repeat('b', 64))),
                gen_random_uuid()
            );
            RAISE EXCEPTION 'HappyWan changed fingerprint was not rejected';
        EXCEPTION WHEN unique_violation THEN
            NULL;
        END;

        SELECT balance_tokens INTO v_balance_after
          FROM public.bot_user_balance WHERE telegram_user_id = v_user_id;
        IF v_balance_after <> v_balance_before - 1 THEN
            RAISE EXCEPTION 'HappyWan charge changed balance by an unexpected amount';
        END IF;

        v_refund_first := to_jsonb(public.nabex_seedance25_refund_once(
            v_user_id, 1, 'happywan_video_refund', v_ref, v_meta, gen_random_uuid()
        ));
        v_refund_repeat := to_jsonb(public.nabex_seedance25_refund_once(
            v_user_id, 1, 'happywan_video_refund', v_ref, v_meta, gen_random_uuid()
        ));

        v_refund_first_ok := CASE
            WHEN jsonb_typeof(v_refund_first) = 'boolean' THEN (v_refund_first #>> '{}')::boolean
            WHEN jsonb_typeof(v_refund_first) = 'string' THEN (v_refund_first #>> '{}')::boolean
            WHEN jsonb_typeof(v_refund_first) = 'object' THEN coalesce(
                nullif(v_refund_first->>'nabex_seedance25_refund_once', '')::boolean,
                nullif(v_refund_first->>'result', '')::boolean,
                nullif(v_refund_first->>'ok', '')::boolean,
                nullif(v_refund_first->>'refunded', '')::boolean
            )
            ELSE NULL
        END;
        v_refund_repeat_ok := CASE
            WHEN jsonb_typeof(v_refund_repeat) = 'boolean' THEN (v_refund_repeat #>> '{}')::boolean
            WHEN jsonb_typeof(v_refund_repeat) = 'string' THEN (v_refund_repeat #>> '{}')::boolean
            WHEN jsonb_typeof(v_refund_repeat) = 'object' THEN coalesce(
                nullif(v_refund_repeat->>'nabex_seedance25_refund_once', '')::boolean,
                nullif(v_refund_repeat->>'result', '')::boolean,
                nullif(v_refund_repeat->>'ok', '')::boolean,
                nullif(v_refund_repeat->>'refunded', '')::boolean
            )
            ELSE NULL
        END;

        IF v_refund_first_ok IS NOT TRUE OR v_refund_repeat_ok IS DISTINCT FROM false THEN
            RAISE EXCEPTION 'HappyWan idempotent refund test failed';
        END IF;

        SELECT balance_tokens INTO v_balance_after
          FROM public.bot_user_balance WHERE telegram_user_id = v_user_id;
        IF v_balance_after <> v_balance_before THEN
            RAISE EXCEPTION 'HappyWan charge/refund did not restore the original balance';
        END IF;

        SELECT count(*) INTO v_charge_rows
          FROM public.bot_balance_ledger
         WHERE telegram_user_id = v_user_id AND reason = 'happywan_video' AND ref_id = v_ref;
        SELECT count(*) INTO v_refund_rows
          FROM public.bot_balance_ledger
         WHERE telegram_user_id = v_user_id AND reason = 'happywan_video_refund' AND ref_id = v_ref;
        IF v_charge_rows <> 1 OR v_refund_rows <> 1 THEN
            RAISE EXCEPTION 'HappyWan ledger idempotency test produced duplicate rows';
        END IF;

        -- Restore the exact original balance and timestamp and remove both
        -- synthetic ledger entries before the outer COMMIT.
        DELETE FROM public.bot_balance_ledger
         WHERE telegram_user_id = v_user_id
           AND reason IN ('happywan_video', 'happywan_video_refund')
           AND ref_id = v_ref;
        UPDATE public.bot_user_balance
           SET balance_tokens = v_balance_before, updated_at = v_updated_at_before
         WHERE telegram_user_id = v_user_id;
    EXCEPTION WHEN OTHERS THEN
        RAISE EXCEPTION 'HappyWan reversible billing test failed: %', SQLERRM;
    END;
END
$test$;

DO $verify$
DECLARE
    rpc regprocedure := 'public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure;
BEGIN
    IF has_function_privilege('anon', rpc, 'EXECUTE')
       OR has_function_privilege('authenticated', rpc, 'EXECUTE')
       OR NOT has_function_privilege('service_role', rpc, 'EXECUTE') THEN
        RAISE EXCEPTION 'HappyWan billing: final charge RPC privileges are not restricted';
    END IF;
END
$verify$;

COMMIT;

SELECT
    'HAPPYWAN_STAGING_ATOMIC_BILLING_OK' AS result,
    current_database() AS database_name,
    md5(pg_get_functiondef('public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)'::regprocedure)) AS charge_definition_md5;

HAPPYWAN_STAGING_SQL
