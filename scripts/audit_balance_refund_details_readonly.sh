#!/usr/bin/env bash
set -euo pipefail

EXPECTED_HOST='nabex-supabase-stage'
if [[ "$(hostname -s)" != "$EXPECTED_HOST" ]]; then
  echo "STOP: expected host $EXPECTED_HOST; no query was run." >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo 'STOP: root console required; no query was run.' >&2
  exit 2
fi
if ! command -v docker >/dev/null 2>&1 || ! docker container inspect supabase-db >/dev/null 2>&1; then
  echo 'STOP: expected supabase-db container not found; no query was run.' >&2
  exit 2
fi

docker exec -i supabase-db psql -X -w -U postgres -d postgres \
  -v ON_ERROR_STOP=1 -P pager=off -P format=unaligned -P tuples_only=on <<'NABEX_BALANCE_REFUND_AUDIT_SQL'
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '2s';

SELECT E'===== RELEVANT BALANCE TABLE COLUMNS =====\n' ||
       COALESCE(string_agg(
         table_name || '.' || column_name || ' ' || data_type ||
         CASE WHEN is_nullable = 'NO' THEN ' NOT NULL' ELSE '' END ||
         CASE WHEN column_default IS NOT NULL THEN ' DEFAULT ' || column_default ELSE '' END,
         E'\n' ORDER BY table_name, ordinal_position), 'none')
  FROM information_schema.columns
 WHERE table_schema = 'public'
   AND table_name IN (
     'bot_user_balance', 'bot_balance_ledger',
     'partner_commissions', 'partner_balances', 'partner_payouts',
     'nabex_tbank_orders', 'user_subscriptions', 'subscription_events'
   );

SELECT E'\n===== BALANCE TABLE CONSTRAINTS AND INDEXES =====\n' ||
       COALESCE(string_agg(item, E'\n' ORDER BY item), 'none')
  FROM (
    SELECT c.relname || '.' || con.conname || ': ' ||
           pg_catalog.pg_get_constraintdef(con.oid, true) AS item
      FROM pg_catalog.pg_constraint con
      JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public'
       AND c.relname IN ('bot_user_balance','bot_balance_ledger','partner_commissions',
                         'partner_balances','partner_payouts','nabex_tbank_orders')
    UNION ALL
    SELECT i.tablename || '.' || i.indexname || ': ' || i.indexdef
      FROM pg_catalog.pg_indexes i
     WHERE i.schemaname = 'public'
       AND i.tablename IN ('bot_user_balance','bot_balance_ledger','partner_commissions',
                           'partner_balances','partner_payouts','nabex_tbank_orders')
  ) q;

SELECT E'\n===== BALANCE / PAYOUT FUNCTION DEFINITIONS =====\n' ||
       COALESCE(string_agg(
         p.oid::regprocedure::text || E'\n' || pg_catalog.pg_get_functiondef(p.oid),
         E'\n\n' ORDER BY p.oid::regprocedure::text), 'none')
  FROM pg_catalog.pg_proc p
  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public'
   AND p.prokind = 'f'
   AND p.proname IN (
     'nabex_balance_change',
     'partner_apply_topup_commission',
     'partner_create_payout',
     'partner_create_payout_idempotent',
     'partner_mark_payout_paid',
     'partner_reject_payout'
   );

SELECT E'\n===== BALANCE TABLE COUNTS ONLY =====\n' ||
       'bot_balance_ledger rows=' || (SELECT count(*) FROM public.bot_balance_ledger)::text ||
       E'\npartner_commissions rows=' || (SELECT count(*) FROM public.partner_commissions)::text ||
       E'\npartner_payouts rows=' || (SELECT count(*) FROM public.partner_payouts)::text;

COMMIT;
\echo READ_ONLY_BALANCE_REFUND_AUDIT_OK
NABEX_BALANCE_REFUND_AUDIT_SQL
