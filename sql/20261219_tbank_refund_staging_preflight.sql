-- READ-ONLY STAGING PREFLIGHT. Safe to run with a read-only database role.
-- Returns schema metadata only; does not read customer/payment rows or change objects.
-- Run against the explicitly identified NABEX staging database, never Production.

-- 1) Relevant tables and their columns/types/defaults/nullability.
SELECT table_schema, table_name, ordinal_position, column_name, data_type,
       udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name IN (
    'nabex_tbank_orders',
    'bot_user_balance',
    'bot_balance_ledger',
    'user_subscriptions',
    'subscription_events',
    'partner_commissions',
    'partner_balances',
    'partner_referrals',
    'partner_payouts'
  )
ORDER BY table_name, ordinal_position;

-- 2) Constraints and indexes on the same tables.
SELECT c.conrelid::regclass::text AS table_name, c.conname,
       c.contype, pg_get_constraintdef(c.oid, true) AS definition,
       c.convalidated
FROM pg_catalog.pg_constraint c
WHERE c.conrelid IN (
  SELECT to_regclass(format('public.%I', table_name))
  FROM (VALUES
    ('nabex_tbank_orders'),
    ('bot_user_balance'),
    ('bot_balance_ledger'),
    ('user_subscriptions'),
    ('subscription_events'),
    ('partner_commissions'),
    ('partner_balances'),
    ('partner_referrals'),
    ('partner_payouts')
  ) AS wanted(table_name)
  WHERE to_regclass(format('public.%I', table_name)) IS NOT NULL
)
ORDER BY table_name, c.conname;

SELECT schemaname, tablename, indexname, indexdef
FROM pg_catalog.pg_indexes
WHERE schemaname = 'public'
  AND tablename IN (
    'nabex_tbank_orders','bot_user_balance','bot_balance_ledger',
    'user_subscriptions','subscription_events',
    'partner_commissions','partner_balances','partner_referrals','partner_payouts'
  )
ORDER BY tablename, indexname;

-- 3) Exact installed RPC signatures, security modes, search_path and ACL.
SELECT p.oid::regprocedure::text AS signature,
       pg_get_userbyid(p.proowner) AS owner,
       p.prosecdef AS security_definer,
       p.proconfig AS function_settings,
       pg_get_function_identity_arguments(p.oid) AS identity_arguments,
       pg_get_function_result(p.oid) AS result_type,
       p.proacl AS acl,
       pg_get_functiondef(p.oid) AS definition
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public'
  AND p.proname IN (
    'nabex_apply_tbank_order',
    'nabex_balance_change',
    'partner_apply_topup_commission',
    'partner_apply_topup_commission_guarded',
    'partner_create_payout',
    'partner_create_payout_idempotent',
    'partner_mark_payout_paid',
    'partner_reject_payout'
  )
ORDER BY p.proname, p.oid::regprocedure::text;

-- 4) RLS status and policies for the relevant tables.
SELECT c.relname AS table_name, c.relrowsecurity AS rls_enabled,
       c.relforcerowsecurity AS rls_forced
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relname IN (
    'nabex_tbank_orders','bot_user_balance','bot_balance_ledger',
    'user_subscriptions','subscription_events',
    'partner_commissions','partner_balances','partner_referrals','partner_payouts'
  )
ORDER BY c.relname;

SELECT schemaname, tablename, policyname, permissive, roles,
       cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = 'public'
  AND tablename IN (
    'nabex_tbank_orders','bot_user_balance','bot_balance_ledger',
    'user_subscriptions','subscription_events',
    'partner_commissions','partner_balances','partner_referrals','partner_payouts'
  )
ORDER BY tablename, policyname;

-- 5) Triggers affecting those tables (definition only).
SELECT n.nspname AS schema_name, c.relname AS table_name, t.tgname,
       pg_get_triggerdef(t.oid, true) AS definition
FROM pg_catalog.pg_trigger t
JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE NOT t.tgisinternal
  AND n.nspname = 'public'
  AND c.relname IN (
    'nabex_tbank_orders','bot_user_balance','bot_balance_ledger',
    'user_subscriptions','subscription_events',
    'partner_commissions','partner_balances','partner_referrals','partner_payouts'
  )
ORDER BY c.relname, t.tgname;

-- 6) Discover candidate token provenance/consumption tables by name only.
-- This is catalog metadata, not application/customer data.
SELECT n.nspname AS schema_name, c.relname AS relation_name,
       c.relkind AS relation_kind
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
  AND c.relkind IN ('r', 'p', 'v', 'm')
  AND (
    c.relname ILIKE '%token%'
    OR c.relname ILIKE '%debit%'
    OR c.relname ILIKE '%consum%'
    OR c.relname ILIKE '%balance%'
    OR c.relname ILIKE '%generation%'
  )
ORDER BY n.nspname, c.relname;
