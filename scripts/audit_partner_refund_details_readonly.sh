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
if ! command -v docker >/dev/null 2>&1 || ! docker container inspect supabase-db >/dev/null 2>&1; then
  echo 'STOP: expected Docker container supabase-db was not found; no query was run.' >&2
  exit 2
fi

docker exec -i supabase-db psql -X -w -U postgres -d postgres \
  -v ON_ERROR_STOP=1 -P pager=off <<'NABEX_PARTNER_REFUND_DETAIL_SQL'
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '2s';
\pset format unaligned
\pset tuples_only on

SELECT E'\n===== DATABASE / ROLE =====\n' ||
       current_database() || ' / ' || current_user;

SELECT E'\n===== TABLE COLUMNS: ' || table_name || E' =====\n' ||
       string_agg(ordinal_position || '. ' || column_name || ' ' || data_type ||
                  CASE WHEN is_nullable = 'NO' THEN ' NOT NULL' ELSE '' END ||
                  CASE WHEN column_default IS NOT NULL THEN ' DEFAULT ' || column_default ELSE '' END,
                  E'\n' ORDER BY ordinal_position)
  FROM information_schema.columns
 WHERE table_schema = 'public'
   AND table_name IN ('nabex_tbank_orders', 'partner_commissions', 'partner_balances')
 GROUP BY table_name
 ORDER BY table_name;

SELECT E'\n===== FUNCTION: ' || p.oid::regprocedure::text || E' =====\n' ||
       pg_catalog.pg_get_functiondef(p.oid)
  FROM pg_catalog.pg_proc p
  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public'
   AND p.prokind = 'f'
   AND p.proname IN (
       'nabex_apply_tbank_order',
       'partner_apply_topup_commission',
       'nabex_balance_change'
   )
 ORDER BY p.proname, p.oid::regprocedure::text;

SELECT E'\n===== FUNCTIONS THAT MENTION PARTNER ACCOUNTING AND REFUNDS =====\n' ||
       string_agg(p.oid::regprocedure::text || E'\n' ||
                  pg_catalog.pg_get_functiondef(p.oid), E'\n\n' ORDER BY p.oid::regprocedure::text)
  FROM pg_catalog.pg_proc p
  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public'
   AND p.prokind = 'f'
   AND pg_catalog.pg_get_functiondef(p.oid) ~* '(partner_commissions|partner_balances)'
   AND pg_catalog.pg_get_functiondef(p.oid) ~* '(refund|revers|cancel|chargeback)';

SELECT E'\n===== COMMISSION / BALANCE CONSTRAINTS =====\n' ||
       string_agg(c.relname || '.' || con.conname || ': ' ||
                  pg_catalog.pg_get_constraintdef(con.oid, true), E'\n' ORDER BY c.relname, con.conname)
  FROM pg_catalog.pg_constraint con
  JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public'
   AND c.relname IN ('nabex_tbank_orders', 'partner_commissions', 'partner_balances');

SELECT E'\n===== COMMISSION COUNTS BY STATUS / PROVIDER =====\n' ||
       COALESCE(string_agg(payment_provider || ' / ' || status || ': ' || row_count ||
                           ' rows, ' || commission_rub || ' RUB', E'\n'
                           ORDER BY payment_provider, status), 'no rows')
  FROM (
       SELECT COALESCE(payment_provider, '(null)') AS payment_provider,
              COALESCE(status, '(null)') AS status,
              count(*)::text AS row_count,
              round(COALESCE(sum(commission_amount_rub), 0), 2)::text AS commission_rub
         FROM public.partner_commissions
        GROUP BY payment_provider, status
  ) s;

COMMIT;
\echo READ_ONLY_PARTNER_REFUND_DETAILS_OK
NABEX_PARTNER_REFUND_DETAIL_SQL
