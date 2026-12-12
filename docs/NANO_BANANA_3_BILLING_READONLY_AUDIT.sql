-- Read-only inspection for the Nano Banana 3 billing contract.
-- This file is documentation only. Do not execute as a migration.
-- It contains SELECT statements only; it does not change schema, data, or privileges.

-- 1) Retrieve the exact deployed function signatures and definitions.
SELECT
    n.nspname AS schema_name,
    p.proname AS function_name,
    pg_get_function_identity_arguments(p.oid) AS identity_arguments,
    pg_get_function_result(p.oid) AS result_type,
    pg_get_functiondef(p.oid) AS function_definition
FROM pg_proc AS p
JOIN pg_namespace AS n ON n.oid = p.pronamespace
WHERE n.nspname = 'public'
  AND p.proname IN (
      'nabex_wan3_charge_once',
      'nabex_seedance25_refund_once'
  )
ORDER BY p.proname, pg_get_function_identity_arguments(p.oid);

-- 2) Inspect EXECUTE privileges for the standard Supabase API roles.
SELECT
    n.nspname AS schema_name,
    p.proname AS function_name,
    r.rolname AS role_name,
    has_function_privilege(r.oid, p.oid, 'EXECUTE') AS can_execute
FROM pg_proc AS p
JOIN pg_namespace AS n ON n.oid = p.pronamespace
CROSS JOIN pg_roles AS r
WHERE n.nspname = 'public'
  AND p.proname IN (
      'nabex_wan3_charge_once',
      'nabex_seedance25_refund_once'
  )
  AND r.rolname IN ('anon', 'authenticated', 'service_role', 'postgres')
ORDER BY p.proname, r.rolname;

-- 3) Inspect the ledger table shape without reading user balances or ledger rows.
SELECT
    column_name,
    data_type,
    is_nullable
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'bot_balance_ledger'
ORDER BY ordinal_position;
