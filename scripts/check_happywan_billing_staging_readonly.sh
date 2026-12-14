#!/usr/bin/env bash
# Read-only verification of the HappyWan billing RPC on Timeweb staging.
# This script performs SELECTs only. It never creates, updates, or deletes data.
set -euo pipefail

if [[ "$(hostname -s)" != "nabex-supabase-stage" ]]; then
  echo "STOP: expected Timeweb host nabex-supabase-stage; nothing was queried." >&2
  exit 2
fi
if [[ "$(id -u)" != "0" ]]; then
  echo "STOP: open the root console on nabex-supabase-stage; nothing was queried." >&2
  exit 2
fi
if [[ "$(docker inspect --format '{{.State.Running}}' supabase-db 2>/dev/null || true)" != "true" ]]; then
  echo "STOP: staging container supabase-db is not running; nothing was queried." >&2
  exit 2
fi

echo "READ-ONLY target verified: nabex-supabase-stage / supabase-db / postgres."
docker exec -i -u postgres supabase-db psql -X -w -U supabase_admin -d postgres -v ON_ERROR_STOP=1 <<'HAPPYWAN_READONLY_SQL'
\pset pager off
BEGIN READ ONLY;
WITH
charge AS (
    SELECT to_regprocedure('public.nabex_wan3_charge_once(bigint,integer,text,uuid,jsonb,uuid)') AS fn
),
refund AS (
    SELECT to_regprocedure('public.nabex_seedance25_refund_once(bigint,integer,text,uuid,jsonb,uuid)') AS fn
)
SELECT
    current_database() = 'postgres' AS expected_database,
    to_regclass('public.bot_balance_ledger') IS NOT NULL AS ledger_table_present,
    to_regclass('public.bot_user_balance') IS NOT NULL AS balance_table_present,
    charge.fn IS NOT NULL AS atomic_charge_rpc_present,
    refund.fn IS NOT NULL AS atomic_refund_rpc_present,
    CASE WHEN charge.fn IS NOT NULL
         THEN position('happywan_video' IN pg_get_functiondef(charge.fn::oid)) > 0
         ELSE false END AS happywan_charge_reason_allowed,
    CASE WHEN charge.fn IS NOT NULL
         THEN position('HAPPYWAN_INVALID_METADATA' IN pg_get_functiondef(charge.fn::oid)) > 0
         ELSE false END AS happywan_metadata_validation_present,
    CASE WHEN charge.fn IS NOT NULL AND to_regrole('anon') IS NOT NULL
         THEN has_function_privilege('anon', charge.fn, 'EXECUTE')
         ELSE NULL END AS anon_can_execute_charge,
    CASE WHEN charge.fn IS NOT NULL AND to_regrole('authenticated') IS NOT NULL
         THEN has_function_privilege('authenticated', charge.fn, 'EXECUTE')
         ELSE NULL END AS authenticated_can_execute_charge,
    CASE WHEN charge.fn IS NOT NULL AND to_regrole('service_role') IS NOT NULL
         THEN has_function_privilege('service_role', charge.fn, 'EXECUTE')
         ELSE NULL END AS service_role_can_execute_charge,
    CASE WHEN refund.fn IS NOT NULL
         THEN position('pg_advisory_xact_lock' IN pg_get_functiondef(refund.fn::oid)) > 0
         ELSE false END AS refund_rpc_uses_advisory_lock,
    CASE WHEN refund.fn IS NOT NULL AND to_regrole('anon') IS NOT NULL
         THEN has_function_privilege('anon', refund.fn, 'EXECUTE')
         ELSE NULL END AS anon_can_execute_refund,
    CASE WHEN refund.fn IS NOT NULL AND to_regrole('authenticated') IS NOT NULL
         THEN has_function_privilege('authenticated', refund.fn, 'EXECUTE')
         ELSE NULL END AS authenticated_can_execute_refund,
    CASE WHEN refund.fn IS NOT NULL AND to_regrole('service_role') IS NOT NULL
         THEN has_function_privilege('service_role', refund.fn, 'EXECUTE')
         ELSE NULL END AS service_role_can_execute_refund
FROM charge CROSS JOIN refund;
COMMIT;
HAPPYWAN_READONLY_SQL
