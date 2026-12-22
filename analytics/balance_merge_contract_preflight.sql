-- Inspect the deployed billing RPC in an approved read-only session.
-- This query reads catalog metadata. It never invokes the billing RPC.
WITH candidates AS (
    SELECT p.oid, p.pronamespace, p.proowner, p.prosecdef, p.proacl,
           p.proconfig, pg_catalog.pg_get_function_identity_arguments(p.oid) AS arguments
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
     WHERE n.nspname = 'public'
       AND p.proname = 'nabex_balance_merge'
       AND p.prokind = 'f'
)
SELECT CASE WHEN c.oid IS NULL THEN 'MISSING' ELSE 'FOUND' END AS status,
       c.arguments,
       pg_catalog.pg_get_function_result(c.oid) AS result_type,
       pg_catalog.pg_get_userbyid(c.proowner) AS function_owner,
       c.prosecdef AS security_definer,
       (SELECT setting
          FROM pg_catalog.unnest(c.proconfig) AS settings(setting)
         WHERE setting LIKE 'search_path=%') AS search_path_setting,
       CASE WHEN c.oid IS NOT NULL THEN EXISTS (
           SELECT 1
             FROM pg_catalog.aclexplode(
                 COALESCE(c.proacl, pg_catalog.acldefault('f', c.proowner))
             ) AS acl
            WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
       ) END AS public_execute_granted,
       (SELECT pg_catalog.jsonb_object_agg(r.rolname,
                   pg_catalog.has_schema_privilege(r.oid, c.pronamespace, 'USAGE')
                   AND pg_catalog.has_function_privilege(r.oid, c.oid, 'EXECUTE'))
          FROM pg_catalog.pg_roles r
         WHERE c.oid IS NOT NULL
           AND r.rolname IN ('anon', 'authenticated', 'service_role', 'nabex_analytics_mcp')
       ) AS role_can_execute,
       pg_catalog.pg_get_functiondef(c.oid) AS function_definition
  FROM (VALUES (1)) AS expected(single_row)
  LEFT JOIN candidates c ON true
 ORDER BY c.arguments;
