-- Read-only schema and trigger audit required before designing a commission-only RPC.
-- Run only against the Timeweb staging database nabex-supabase-stage / supabase-db.
-- No data or schema changes are performed.
BEGIN READ ONLY;

-- 1) Exact deployed commission RPC definitions.
SELECT n.nspname AS schema_name,
       p.proname AS function_name,
       pg_get_function_identity_arguments(p.oid) AS identity_arguments,
       pg_get_functiondef(p.oid) AS function_definition,
       p.prosecdef AS security_definer,
       pg_get_userbyid(p.proowner) AS owner
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public'
  AND p.proname IN (
      'partner_apply_topup_commission',
      'partner_apply_topup_commission_guarded'
  )
ORDER BY p.proname, pg_get_function_identity_arguments(p.oid);

-- 2) Exact column definitions for the partner and payment source tables.
SELECT c.table_schema, c.table_name, c.ordinal_position, c.column_name,
       c.data_type, c.udt_name, c.is_nullable, c.column_default,
       c.numeric_precision, c.numeric_scale, c.character_maximum_length
FROM information_schema.columns c
WHERE c.table_schema = 'public'
  AND c.table_name IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents'
  )
ORDER BY c.table_name, c.ordinal_position;

-- 3) Primary, unique, foreign-key and check constraints.
SELECT n.nspname AS schema_name, t.relname AS table_name,
       con.conname AS constraint_name,
       CASE con.contype
         WHEN 'p' THEN 'PRIMARY KEY'
         WHEN 'u' THEN 'UNIQUE'
         WHEN 'f' THEN 'FOREIGN KEY'
         WHEN 'c' THEN 'CHECK'
         WHEN 'x' THEN 'EXCLUSION'
         ELSE con.contype::text
       END AS constraint_type,
       pg_get_constraintdef(con.oid, true) AS definition,
       con.convalidated AS validated
FROM pg_catalog.pg_constraint con
JOIN pg_catalog.pg_class t ON t.oid = con.conrelid
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
WHERE n.nspname = 'public'
  AND t.relname IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents'
  )
ORDER BY t.relname, con.conname;

-- 4) All indexes, including partial and expression indexes.
SELECT schemaname, tablename, indexname, indexdef
FROM pg_catalog.pg_indexes
WHERE schemaname = 'public'
  AND tablename IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents'
  )
ORDER BY tablename, indexname;

-- 5) User-defined triggers on these tables and their trigger functions.
SELECT n.nspname AS schema_name, t.relname AS table_name,
       tr.tgname AS trigger_name,
       pg_get_triggerdef(tr.oid, true) AS trigger_definition,
       pn.nspname AS function_schema,
       p.proname AS function_name,
       pg_get_functiondef(p.oid) AS trigger_function_definition
FROM pg_catalog.pg_trigger tr
JOIN pg_catalog.pg_class t ON t.oid = tr.tgrelid
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
JOIN pg_catalog.pg_proc p ON p.oid = tr.tgfoid
JOIN pg_catalog.pg_namespace pn ON pn.oid = p.pronamespace
WHERE NOT tr.tgisinternal
  AND n.nspname = 'public'
  AND t.relname IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents'
  )
ORDER BY t.relname, tr.tgname;

ROLLBACK;
