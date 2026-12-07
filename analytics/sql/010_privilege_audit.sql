-- READ-ONLY privilege audit for an isolated NABEX analytics staging database.
-- This script makes no changes. Any returned finding must be reviewed before
-- the MCP endpoint is considered ready. Run as a DBA/audit role with catalog visibility.

WITH expected_views(schema_name, view_name) AS (
    VALUES
      ('nabex_analytics','client_totals'),
      ('nabex_analytics','daily_payment_ledger'),
      ('nabex_analytics','daily_free_usage'),
      ('nabex_analytics','daily_revenue'),
      ('nabex_analytics','daily_paid_generations'),
      ('nabex_analytics','daily_payment_reconciliation'),
      ('nabex_analytics','daily_token_refunds'),
      ('nabex_analytics','daily_provider_estimates'),
      ('nabex_analytics','daily_cash_refunds'),
      ('nabex_analytics','daily_provider_evidence')
),
expected_raw(schema_name, relation_name) AS (
    VALUES
      ('public','bot_users'),
      ('public','workspace_accounts'),
      ('public','bot_balance_ledger'),
      ('public','free_usage_events'),
      ('public','yookassa_refunds')
),
findings AS (
    SELECT 'MISSING_MCP_ROLE' AS finding, 'nabex_analytics_mcp role does not exist' AS detail
     WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='nabex_analytics_mcp')

    UNION ALL
    SELECT 'MCP_ROLE_PRIVILEGED',
           format('MCP role superuser=%s, bypassrls=%s, rolinherit=%s, rolcanlogin=%s',
                  r.rolsuper,r.rolbypassrls,r.rolinherit,r.rolcanlogin)
      FROM pg_roles r
     WHERE r.rolname='nabex_analytics_mcp'
       AND (r.rolsuper OR r.rolbypassrls OR r.rolinherit)

    UNION ALL
    SELECT 'MCP_ROLE_MISSING_LOGIN',
           'Dedicated runtime role must be LOGIN to authenticate the MCP DSN'
     WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname='nabex_analytics_mcp' AND NOT rolcanlogin)

    UNION ALL
    SELECT 'MISSING_OR_UNSAFE_VIEW',
           format('%I.%I missing or owned by privileged role %I (superuser=%s, bypassrls=%s, login=%s)',
                  e.schema_name,e.view_name,r.rolname,r.rolsuper,r.rolbypassrls,r.rolcanlogin)
      FROM expected_views e
      LEFT JOIN pg_namespace n ON n.nspname=e.schema_name
      LEFT JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=e.view_name AND c.relkind='v'
      LEFT JOIN pg_roles r ON r.oid=c.relowner
     WHERE c.oid IS NULL OR r.rolsuper OR r.rolbypassrls OR r.rolcanlogin

    UNION ALL
    SELECT 'VIEW_OWNER_OWNS_SOURCE_TABLE',
           format('View owner %I also owns source relation %I.%I',owner.rolname,sn.nspname,src.relname)
      FROM expected_views e
      JOIN pg_namespace vn ON vn.nspname=e.schema_name
      JOIN pg_class v ON v.relnamespace=vn.oid AND v.relname=e.view_name AND v.relkind='v'
      JOIN pg_roles owner ON owner.oid=v.relowner
      JOIN pg_class src ON src.relowner=v.relowner AND src.relkind IN ('r','p')
      JOIN pg_namespace sn ON sn.oid=src.relnamespace
     WHERE sn.nspname='public'

    UNION ALL
    SELECT 'VIEW_OWNER_INHERITS_ROLE',
           format('View owner %I inherits privileges from role %I',owner.rolname,parent.rolname)
      FROM expected_views e
      JOIN pg_namespace vn ON vn.nspname=e.schema_name
      JOIN pg_class v ON v.relnamespace=vn.oid AND v.relname=e.view_name AND v.relkind='v'
      JOIN pg_roles owner ON owner.oid=v.relowner
      JOIN pg_auth_members m ON m.member=owner.oid
      JOIN pg_roles parent ON parent.oid=m.roleid

    UNION ALL
    SELECT 'SECURITY_DEFINER_FUNCTION_OWNER_INHERITS_ROLE',
           format('Function owner %I inherits privileges from role %I for %I.%I',
                  owner.rolname,parent.rolname,n.nspname,p.proname)
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN pg_roles owner ON owner.oid=p.proowner
      JOIN pg_auth_members m ON m.member=owner.oid
      JOIN pg_roles parent ON parent.oid=m.roleid
     WHERE n.nspname='nabex_analytics' AND p.prosecdef

    UNION ALL
    SELECT 'SECURITY_DEFINER_FUNCTION_OWNER_OWNS_SOURCE_TABLE',
           format('Function owner %I also owns source relation %I.%I',
                  owner.rolname,sn.nspname,src.relname)
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN pg_roles owner ON owner.oid=p.proowner
      JOIN pg_class src ON src.relowner=owner.oid AND src.relkind IN ('r','p')
      JOIN pg_namespace sn ON sn.oid=src.relnamespace
     WHERE n.nspname='nabex_analytics' AND p.prosecdef
       AND sn.nspname IN ('public','nabex_analytics')

    UNION ALL
    SELECT 'PUBLIC_CAN_READ_AGGREGATE_VIEW',
           format('PUBLIC has %s on %I.%I',a.privilege_type,e.schema_name,e.view_name)
      FROM expected_views e
      JOIN pg_namespace n ON n.nspname=e.schema_name
      JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=e.view_name AND c.relkind='v'
      CROSS JOIN LATERAL aclexplode(coalesce(c.relacl, acldefault('r',c.relowner))) a
     WHERE a.grantee=0 AND a.privilege_type IN ('SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER')

    UNION ALL
    SELECT 'MCP_HAS_RAW_TABLE_PRIVILEGE',
           format('MCP role has %s on %I.%I',p.privilege_type,p.table_schema,p.table_name)
      FROM information_schema.role_table_grants p
      JOIN expected_raw e ON e.schema_name=p.table_schema AND e.relation_name=p.table_name
     WHERE p.grantee='nabex_analytics_mcp'

    UNION ALL
    SELECT 'MCP_HAS_SCHEMA_CREATE',
           format('MCP role has CREATE on schema %I',n.nspname)
      FROM pg_namespace n
     WHERE has_schema_privilege(
               (SELECT oid FROM pg_roles WHERE rolname='nabex_analytics_mcp'),
               n.oid,'CREATE')
       AND n.nspname IN ('public','nabex_analytics')

    UNION ALL
    SELECT 'MCP_INHERITS_ROLE',
           format('MCP role is a member of %I',parent.rolname)
      FROM pg_auth_members m
      JOIN pg_roles child ON child.oid=m.member
      JOIN pg_roles parent ON parent.oid=m.roleid
     WHERE child.rolname='nabex_analytics_mcp'

    UNION ALL
    SELECT 'SECURITY_DEFINER_FUNCTION_HAS_PRIVILEGED_OWNER',
           format('%I.%I owned by %I (superuser=%s, bypassrls=%s, login=%s)',
                  n.nspname,p.proname,r.rolname,r.rolsuper,r.rolbypassrls,r.rolcanlogin)
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid=p.pronamespace
      JOIN pg_roles r ON r.oid=p.proowner
     WHERE n.nspname='nabex_analytics'
       AND p.prosecdef
       AND (r.rolsuper OR r.rolbypassrls OR r.rolcanlogin)

    UNION ALL
    SELECT 'PUBLIC_EXECUTE_ON_ANALYTICS_FUNCTION',
           format('PUBLIC can execute %I.%I',n.nspname,p.proname)
      FROM pg_proc p
      JOIN pg_namespace n ON n.oid=p.pronamespace
      CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f',p.proowner))) a
     WHERE n.nspname='nabex_analytics'
       AND a.grantee=0 AND a.privilege_type='EXECUTE'
)
SELECT finding, detail FROM findings ORDER BY finding, detail;

-- Expected view access for MCP. Review this separately; missing grants are also
-- blockers, but are not privilege escalations.
WITH expected_views(schema_name, view_name) AS (
    VALUES
      ('nabex_analytics','client_totals'),
      ('nabex_analytics','daily_payment_ledger'),
      ('nabex_analytics','daily_free_usage'),
      ('nabex_analytics','daily_revenue'),
      ('nabex_analytics','daily_paid_generations'),
      ('nabex_analytics','daily_payment_reconciliation'),
      ('nabex_analytics','daily_token_refunds'),
      ('nabex_analytics','daily_provider_estimates'),
      ('nabex_analytics','daily_cash_refunds'),
      ('nabex_analytics','daily_provider_evidence')
)
SELECT e.schema_name, e.view_name,
       CASE WHEN r.oid IS NULL THEN false
            ELSE has_table_privilege(r.oid,
                 format('%I.%I',e.schema_name,e.view_name),'SELECT')
       END AS mcp_can_select
  FROM expected_views e
  LEFT JOIN pg_roles r ON r.rolname='nabex_analytics_mcp'
 ORDER BY e.view_name;
