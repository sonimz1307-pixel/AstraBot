-- Read-only schema and trigger audit required before designing a commission-only RPC.
-- Run only against the Timeweb staging database nabex-supabase-stage / supabase-db.
-- No data or schema changes are performed.
BEGIN READ ONLY;
SELECT current_setting('transaction_read_only') AS audit_read_only,
       current_setting('server_version_num') AS server_version_num;

-- 0) Schema presence, ownership, and object inventory (including private candidate tables).
SELECT n.nspname AS schema_name, pg_get_userbyid(n.nspowner) AS owner,
       n.nspacl AS raw_acl
FROM pg_catalog.pg_namespace n
WHERE n.nspname IN ('public','partner_rewards_private')
ORDER BY n.nspname;

SELECT n.nspname AS schema_name, c.relname AS object_name,
       c.relkind AS object_kind, pg_get_userbyid(c.relowner) AS owner,
       c.relrowsecurity AS row_level_security,
       c.relforcerowsecurity AS force_row_level_security
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname IN ('public','partner_rewards_private')
  AND c.relkind IN ('r','p','v','m','S','f')
ORDER BY n.nspname,c.relname;

-- Show missing objects even when the private schema is absent.
SELECT expected.name, c.oid IS NOT NULL AS table_present
FROM (VALUES ('token_purchase_events'), ('provider_refund_evidence')) AS expected(name)
LEFT JOIN pg_catalog.pg_namespace n ON n.nspname='partner_rewards_private'
LEFT JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid
    AND c.relname=expected.name AND c.relkind IN ('r','p')
ORDER BY expected.name;

-- Role attributes, memberships, and schema default privileges.
SELECT rolname, rolsuper, rolbypassrls, rolcanlogin, rolinherit
FROM pg_catalog.pg_roles
WHERE rolname IN ('postgres','service_role','authenticated','anon')
ORDER BY rolname;

SELECT pg_get_userbyid(m.member) AS member,
       pg_get_userbyid(m.roleid) AS granted_role,
       m.admin_option,
       (to_jsonb(m)->>'inherit_option')::boolean AS inherit_option,
       (to_jsonb(m)->>'set_option')::boolean AS set_option
FROM pg_catalog.pg_auth_members m
WHERE pg_get_userbyid(m.member) IN ('service_role','authenticated','anon')
   OR pg_get_userbyid(m.roleid) IN ('service_role','authenticated','anon')
ORDER BY member,granted_role;

SELECT n.nspname AS schema_name, pg_get_userbyid(d.defaclrole) AS owner,
       d.defaclobjtype, d.defaclacl
FROM pg_catalog.pg_default_acl d
LEFT JOIN pg_catalog.pg_namespace n ON n.oid=d.defaclnamespace
WHERE n.nspname IN ('public','partner_rewards_private')
ORDER BY n.nspname,d.defaclobjtype;

-- Row-level security policies on partner and private reward objects.
SELECT schemaname, tablename, policyname, permissive, roles,
       cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname IN ('public','partner_rewards_private')
  AND (schemaname='partner_rewards_private'
       OR tablename IN ('partner_profiles','partner_referrals','partner_commissions',
                        'partner_balances','partner_payouts','nabex_tbank_orders',
                        'yookassa_payment_intents','workspace_accounts','bot_balance_ledger'))
ORDER BY schemaname,tablename,policyname;

-- 1) Exact deployed commission RPC definitions.
SELECT n.nspname AS schema_name,
       p.proname AS function_name,
       pg_get_function_identity_arguments(p.oid) AS identity_arguments,
       pg_get_functiondef(p.oid) AS function_definition,
       p.prosecdef AS security_definer,
       pg_get_userbyid(p.proowner) AS owner
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE (n.nspname = 'public' AND p.proname IN (
          'partner_apply_topup_commission',
          'partner_apply_topup_commission_guarded',
          'partner_create_payout', 'partner_create_payout_idempotent',
      'nabex_balance_change',
          'nabex_partner_reward_summary',
          'nabex_prepare_partner_token_purchase',
          'nabex_credit_verified_partner_purchase',
          'nabex_record_provider_refund_evidence',
          'nabex_list_partner_token_payments_for_refund_audit'
      ))
   OR (n.nspname = 'partner_rewards_private' AND p.proname IN (
          'credit', 'credit_verified', 'prepare_token_purchase',
          'credit_token_purchase_verified', 'record_provider_refund_evidence'
      ))
ORDER BY p.proname, pg_get_function_identity_arguments(p.oid);

-- 2) Exact column definitions for the partner and payment source tables.
SELECT c.table_schema, c.table_name, c.ordinal_position, c.column_name,
       c.data_type, c.udt_name, c.is_nullable, c.column_default,
       c.numeric_precision, c.numeric_scale, c.character_maximum_length
FROM information_schema.columns c
WHERE (c.table_schema = 'public'
  AND c.table_name IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents',
      'workspace_accounts', 'bot_balance_ledger'
  ))
  OR c.table_schema = 'partner_rewards_private'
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
WHERE (n.nspname = 'public'
  AND t.relname IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents',
      'workspace_accounts', 'bot_balance_ledger'
  ))
  OR n.nspname = 'partner_rewards_private'
ORDER BY n.nspname, t.relname, con.conname;

-- 4) All indexes, including partial and expression indexes.
SELECT schemaname, tablename, indexname, indexdef
FROM pg_catalog.pg_indexes
WHERE (schemaname = 'public'
  AND tablename IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents',
      'workspace_accounts', 'bot_balance_ledger'
  ))
  OR schemaname = 'partner_rewards_private'
ORDER BY schemaname, tablename, indexname;

-- 5) Balance RPC contract used by token rewards and current dashboard identity mapping.
SELECT n.nspname AS schema_name, p.proname AS function_name,
       pg_get_function_identity_arguments(p.oid) AS identity_arguments,
       pg_get_function_result(p.oid) AS result_type,
       pg_get_functiondef(p.oid) AS function_definition,
       p.prosecdef AS security_definer,
       pg_get_userbyid(p.proowner) AS owner
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
WHERE (n.nspname = 'public' AND p.proname IN (
          'partner_create_payout', 'partner_create_payout_idempotent',
      'nabex_balance_change', 'nabex_partner_reward_summary',
          'partner_apply_topup_commission_guarded',
          'nabex_prepare_partner_token_purchase',
          'nabex_credit_verified_partner_purchase',
          'nabex_record_provider_refund_evidence',
          'nabex_list_partner_token_payments_for_refund_audit'
      ))
   OR (n.nspname = 'partner_rewards_private' AND p.proname IN (
          'credit', 'credit_verified', 'prepare_token_purchase',
          'credit_token_purchase_verified', 'record_provider_refund_evidence'
      ))
ORDER BY p.proname, pg_get_function_identity_arguments(p.oid);

-- 6) Effective grants on the private schema and critical RPCs.
SELECT n.nspname AS schema_name,
       coalesce(r.rolname,'PUBLIC') AS grantee,
       x.privilege_type,
       x.is_grantable
FROM pg_catalog.pg_namespace n
CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce(n.nspacl, pg_catalog.acldefault('n',n.nspowner))) x
LEFT JOIN pg_catalog.pg_roles r ON r.oid=x.grantee
WHERE n.nspname = 'partner_rewards_private'
ORDER BY grantee, privilege_type;

SELECT table_schema, table_name, grantee, privilege_type, is_grantable
FROM information_schema.table_privileges
WHERE table_schema = 'partner_rewards_private'
ORDER BY table_name, grantee, privilege_type;

SELECT routine_schema, routine_name, specific_name, grantee, privilege_type
FROM information_schema.routine_privileges
WHERE routine_schema IN ('public','partner_rewards_private')
  AND routine_name IN (
      'partner_create_payout', 'partner_create_payout_idempotent',
      'nabex_balance_change',
      'nabex_partner_reward_summary',
      'nabex_prepare_partner_token_purchase',
      'nabex_credit_verified_partner_purchase',
      'nabex_record_provider_refund_evidence',
      'nabex_list_partner_token_payments_for_refund_audit',
      'credit_token_purchase_verified',
      'prepare_token_purchase',
      'record_provider_refund_evidence'
  )
ORDER BY routine_schema, routine_name, grantee, privilege_type;

-- 7) User-defined triggers on these tables and their trigger functions.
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
  AND ((n.nspname = 'public'
  AND t.relname IN (
      'partner_profiles', 'partner_referrals', 'partner_commissions',
      'partner_balances', 'partner_payouts',
      'nabex_tbank_orders', 'yookassa_payment_intents',
      'workspace_accounts', 'bot_balance_ledger'
  ))
  OR n.nspname = 'partner_rewards_private')
ORDER BY n.nspname, t.relname, tr.tgname;

ROLLBACK;
