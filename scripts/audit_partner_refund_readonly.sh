#!/usr/bin/env bash
set -euo pipefail

EXPECTED_HOST='nabex-supabase-stage'
if [[ "$(hostname -s)" != "$EXPECTED_HOST" ]]; then
  echo "STOP: expected host $EXPECTED_HOST; no query was run." >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo 'STOP: open the root console on the expected Timeweb server; no query was run.' >&2
  exit 2
fi
if ! command -v docker >/dev/null 2>&1; then
  echo 'STOP: Docker CLI is unavailable; no query was run.' >&2
  exit 2
fi
if ! docker container inspect supabase-db >/dev/null 2>&1; then
  echo 'STOP: expected container supabase-db was not found; no query was run.' >&2
  exit 2
fi

# Strictly read-only inventory. No table rows containing customer PII are selected.
docker exec -i supabase-db psql -X -w -U postgres -d postgres \
  -v ON_ERROR_STOP=1 -P pager=off <<'NABEX_PARTNER_REFUND_AUDIT_SQL'
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '2s';

\echo '=== DATABASE IDENTITY ==='
SELECT current_database() AS database_name,
       current_setting('server_version') AS postgres_version,
       current_user AS connected_role;

\echo '=== RELEVANT FUNCTION INVENTORY ==='
SELECT n.nspname AS schema_name,
       p.proname AS function_name,
       pg_get_function_identity_arguments(p.oid) AS arguments,
       pg_get_function_result(p.oid) AS return_type,
       p.prosecdef AS security_definer,
       pg_get_userbyid(p.proowner) AS owner
  FROM pg_catalog.pg_proc p
  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public'
   AND p.prokind IN ('f', 'p')
   AND (p.proname ILIKE '%partner%'
        OR p.proname ILIKE '%tbank%'
        OR p.proname ILIKE '%refund%'
        OR p.proname ILIKE '%reverse%'
        OR p.proname ILIKE '%revert%')
 ORDER BY p.proname, arguments;

\echo '=== RELEVANT TABLE COLUMNS ==='
SELECT table_name, ordinal_position, column_name, data_type,
       is_nullable, column_default
  FROM information_schema.columns
 WHERE table_schema = 'public'
   AND table_name IN (
       'partner_profiles', 'partner_referrals', 'partner_commissions',
       'partner_balances', 'partner_payouts', 'partner_payout_idempotency',
       'nabex_tbank_orders', 'yookassa_refunds', 'bot_balance_ledger'
   )
 ORDER BY table_name, ordinal_position;

\echo '=== RELEVANT TABLE CONSTRAINTS ==='
SELECT c.relname AS table_name,
       con.conname AS constraint_name,
       pg_catalog.pg_get_constraintdef(con.oid, true) AS definition
  FROM pg_catalog.pg_constraint con
  JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public'
   AND c.relname IN (
       'partner_profiles', 'partner_referrals', 'partner_commissions',
       'partner_balances', 'partner_payouts', 'partner_payout_idempotency',
       'nabex_tbank_orders', 'yookassa_refunds'
   )
 ORDER BY c.relname, con.conname;

\echo '=== RELEVANT TABLE INDEXES ==='
SELECT tablename, indexname, indexdef
  FROM pg_catalog.pg_indexes
 WHERE schemaname = 'public'
   AND tablename IN (
       'partner_profiles', 'partner_referrals', 'partner_commissions',
       'partner_balances', 'partner_payouts', 'partner_payout_idempotency',
       'nabex_tbank_orders', 'yookassa_refunds'
   )
 ORDER BY tablename, indexname;

\echo '=== RELEVANT NON-INTERNAL TRIGGERS ==='
SELECT c.relname AS table_name,
       t.tgname AS trigger_name,
       pg_catalog.pg_get_triggerdef(t.oid, true) AS definition
  FROM pg_catalog.pg_trigger t
  JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public'
   AND NOT t.tgisinternal
   AND c.relname IN (
       'partner_referrals', 'partner_commissions', 'partner_balances',
       'nabex_tbank_orders', 'bot_balance_ledger'
   )
 ORDER BY c.relname, t.tgname;

\echo '=== COMMISSION AGGREGATES (NO CUSTOMER IDENTIFIERS) ==='
SELECT COALESCE(payment_provider, '(null)') AS payment_provider,
       COALESCE(status, '(null)') AS status,
       count(*) AS commission_rows,
       round(COALESCE(sum(payment_amount_rub), 0), 2) AS source_payments_rub,
       round(COALESCE(sum(commission_amount_rub), 0), 2) AS commissions_rub
  FROM public.partner_commissions
 GROUP BY payment_provider, status
 ORDER BY payment_provider, status;

\echo '=== T-BANK ORDER STATE COUNTS (NO CUSTOMER IDENTIFIERS) ==='
SELECT state, count(*) AS order_count
  FROM public.nabex_tbank_orders
 GROUP BY state
 ORDER BY state;

\echo '=== PAYMENT / PARTNER / REFUND FUNCTION DEFINITIONS ==='
SELECT p.oid::regprocedure::text AS function_signature,
       pg_catalog.pg_get_functiondef(p.oid) AS function_definition
  FROM pg_catalog.pg_proc p
  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public'
   AND p.prokind IN ('f', 'p')
   AND (
       p.proname = 'partner_apply_topup_commission'
       OR p.proname = 'nabex_apply_tbank_order'
       OR (p.proname ILIKE '%partner%' AND p.proname ~* '(refund|reverse|revert|cancel)')
       OR (p.proname ILIKE '%tbank%' AND p.proname ~* '(refund|reverse|revert|cancel)')
       OR (p.proname ILIKE '%refund%' AND p.proname ~* '(partner|tbank)')
   )
 ORDER BY p.proname, function_signature;

COMMIT;
\echo 'READ_ONLY_PARTNER_REFUND_AUDIT_OK'
NABEX_PARTNER_REFUND_AUDIT_SQL
