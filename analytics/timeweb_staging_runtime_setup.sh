#!/usr/bin/env bash
# Provision only the separate NABEX analytics runtime login on Timeweb staging.
# Does not apply migrations, read customer/payment rows, change billing data,
# alter production, or publish PostgreSQL ports.
set -Eeuo pipefail
umask 077

EXPECTED_HOST="nabex-supabase-stage"
CONTAINER="supabase-db"
SOURCE_DB="postgres"
BUDGET_DB="nabex_analytics_budget"
RUNTIME_ROLE="nabex_analytics_runtime"
PERMISSION_ROLE="nabex_analytics_mcp"
ENV_FILE="/root/nabex-analytics-mcp-staging-db.env"
PGPASS_FILE="/tmp/nabex-analytics-runtime.pgpass"

stop() {
    printf 'STOP: %s\n' "$1" >&2
    exit 2
}

[[ "$(hostname -s)" == "$EXPECTED_HOST" ]] || stop "This script is restricted to $EXPECTED_HOST."
[[ "$(id -u)" == "0" ]] || stop "Run from the root console on the staging host."
for command_name in docker openssl python3; do
    command -v "$command_name" >/dev/null 2>&1 || stop "Required command is missing: $command_name"
done
[[ ! -e "$ENV_FILE" ]] || stop "The runtime environment file already exists; inspect the current setup instead of rotating credentials."
[[ "$(docker inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" == "true" ]] || stop "The expected supabase-db container is not running."

# Refuse to enable budget DB connections if PostgreSQL is published on a public
# host interface. The MCP container must join this same Docker network.
PORT_BINDINGS="$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$CONTAINER")"
python3 - "$PORT_BINDINGS" <<'PY' || exit 2
import json
import sys
bindings = json.loads(sys.argv[1]) if sys.argv[1] else None
for port, entries in (bindings or {}).items():
    for entry in entries or []:
        host_ip = entry.get("HostIp", "")
        if host_ip not in ("127.0.0.1", "::1"):
            print(f"STOP: PostgreSQL port {port} is published on a non-loopback address ({host_ip or 'default bind'}).")
            raise SystemExit(2)
PY

NETWORKS_JSON="$(docker inspect --format '{{json .NetworkSettings.Networks}}' "$CONTAINER")"
DOCKER_NETWORK="$(python3 - "$NETWORKS_JSON" <<'PY'
import json
import sys
networks = json.loads(sys.argv[1])
names = sorted(networks)
if len(names) != 1:
    print("STOP: expected exactly one Docker network for supabase-db; inspect network membership first.", file=sys.stderr)
    raise SystemExit(2)
print(names[0])
PY
)" || stop "Could not safely determine the staging Docker network."

admin="postgres"
control() {
    docker exec "$CONTAINER" psql -X -w -v ON_ERROR_STOP=1 -At -U "$admin" -d "$SOURCE_DB" -c "$1"
}
admin_is_superuser() {
    [[ "$(control "SELECT rolsuper FROM pg_catalog.pg_roles WHERE rolname = current_user;" 2>/dev/null || true)" == "t" ]]
}
if ! admin_is_superuser; then
    admin="supabase_admin"
    admin_is_superuser || stop "Cannot access a PostgreSQL administrator in the staging container."
fi

missing_views="$(control "
SELECT coalesce(string_agg(expected.view_name, ', ' ORDER BY expected.view_name), '')
  FROM (VALUES
      ('client_totals'),
      ('daily_payment_ledger'),
      ('daily_free_usage'),
      ('daily_payment_reconciliation'),
      ('daily_cash_refunds'),
      ('daily_token_refunds'),
      ('daily_provider_estimates'),
      ('daily_revenue'),
      ('daily_paid_generations'),
      ('daily_provider_evidence'),
      ('daily_provider_usage'),
      ('daily_provider_usage_cost_estimate'),
      ('daily_tbank_receipts')
  ) expected(view_name)
  LEFT JOIN pg_catalog.pg_namespace n ON n.nspname = 'nabex_analytics'
  LEFT JOIN pg_catalog.pg_class v
    ON v.relnamespace = n.oid AND v.relname = expected.view_name AND v.relkind = 'v'
  LEFT JOIN pg_catalog.pg_roles owner_role ON owner_role.oid = v.relowner
 WHERE v.oid IS NULL
    OR owner_role.rolname <> 'nabex_analytics_view_owner'
;")"
[[ -z "$missing_views" ]] || stop "Required aggregate views are missing or have the wrong owner: $missing_views"

source_ready="$(control "
SELECT
    current_database() = 'postgres'
    AND current_setting('server_version_num')::integer >= 160000
    AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles r
         WHERE r.rolname = 'nabex_analytics_mcp'
           AND NOT (r.rolcanlogin OR r.rolinherit OR r.rolsuper OR r.rolcreatedb
                    OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls)
           AND NOT EXISTS (
               SELECT 1 FROM pg_catalog.pg_auth_members m
                WHERE m.member = r.oid OR m.roleid = r.oid
           )
    )
    AND has_schema_privilege('nabex_analytics_mcp', 'nabex_analytics', 'USAGE')
    AND NOT has_schema_privilege('nabex_analytics_mcp', 'nabex_analytics', 'CREATE')
    AND NOT has_schema_privilege('nabex_analytics_mcp', 'public', 'CREATE')
    AND NOT EXISTS (
        SELECT 1
          FROM (VALUES
              ('client_totals'),
              ('daily_payment_ledger'),
              ('daily_free_usage'),
              ('daily_payment_reconciliation'),
              ('daily_cash_refunds'),
              ('daily_token_refunds'),
              ('daily_provider_estimates'),
              ('daily_revenue'),
              ('daily_paid_generations'),
              ('daily_provider_evidence'),
              ('daily_provider_usage'),
              ('daily_provider_usage_cost_estimate'),
              ('daily_tbank_receipts')
          ) expected(view_name)
          LEFT JOIN pg_catalog.pg_namespace n ON n.nspname = 'nabex_analytics'
          LEFT JOIN pg_catalog.pg_class v
            ON v.relnamespace = n.oid AND v.relname = expected.view_name AND v.relkind = 'v'
          LEFT JOIN pg_catalog.pg_roles owner_role ON owner_role.oid = v.relowner
         WHERE v.oid IS NULL
            OR owner_role.rolname <> 'nabex_analytics_view_owner'
            OR owner_role.rolcanlogin OR owner_role.rolsuper
            OR owner_role.rolbypassrls OR owner_role.rolinherit
            OR owner_role.rolcreatedb OR owner_role.rolcreaterole OR owner_role.rolreplication
            OR NOT has_table_privilege('nabex_analytics_mcp', v.oid, 'SELECT')
            OR CASE WHEN v.oid IS NULL THEN false ELSE EXISTS (
                SELECT 1
                  FROM pg_catalog.aclexplode(
                      coalesce(v.relacl, pg_catalog.acldefault('r', v.relowner))
                  ) acl
                 WHERE acl.grantee = 0 AND acl.privilege_type = 'SELECT'
            ) END
            OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members m
                 WHERE m.member = owner_role.oid OR m.roleid = owner_role.oid
            )
            OR EXISTS (
                SELECT 1
                  FROM pg_catalog.pg_class src
                  JOIN pg_catalog.pg_namespace src_schema ON src_schema.oid = src.relnamespace
                 WHERE src.relowner = owner_role.oid
                   AND src_schema.nspname = 'public'
                   AND src.relkind IN ('r','p')
            )
    )
    -- A view owner's SELECT on the view itself is not enough: ordinary
    -- PostgreSQL views execute against dependencies with the view owner's
    -- privileges. Refuse setup if any required view dependency is unreadable.
    AND NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class view_class
          JOIN pg_catalog.pg_namespace view_schema
            ON view_schema.oid = view_class.relnamespace
          JOIN pg_catalog.pg_rewrite rewrite_rule
            ON rewrite_rule.ev_class = view_class.oid
          JOIN pg_catalog.pg_depend dependency
            ON dependency.classid = 'pg_catalog.pg_rewrite'::regclass
           AND dependency.objid = rewrite_rule.oid
           AND dependency.refclassid = 'pg_catalog.pg_class'::regclass
          JOIN pg_catalog.pg_class source_class
            ON source_class.oid = dependency.refobjid
         WHERE view_schema.nspname = 'nabex_analytics'
           AND view_class.relkind = 'v'
           AND view_class.relname IN (
               'client_totals', 'daily_payment_ledger', 'daily_free_usage',
               'daily_payment_reconciliation', 'daily_cash_refunds',
               'daily_token_refunds', 'daily_provider_estimates', 'daily_revenue',
               'daily_paid_generations', 'daily_provider_evidence',
               'daily_provider_usage', 'daily_provider_usage_cost_estimate',
               'daily_tbank_receipts'
           )
           AND source_class.relkind IN ('r','p','v','m','f')
           AND dependency.refobjid <> view_class.oid
           AND NOT has_table_privilege(
               'nabex_analytics_view_owner', source_class.oid, 'SELECT'
           )
    )
    AND NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public'
           AND c.relkind IN ('r','p','v','m','f')
           AND (
               has_table_privilege('nabex_analytics_mcp', c.oid,
                                   'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
               OR has_any_column_privilege('nabex_analytics_mcp', c.oid,
                                           'SELECT,INSERT,UPDATE,REFERENCES')
           )
    )
    AND NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class v
          JOIN pg_catalog.pg_namespace n ON n.oid = v.relnamespace
         WHERE n.nspname = 'nabex_analytics'
           AND v.relkind = 'v'
           AND (
               has_table_privilege('nabex_analytics_mcp', v.oid,
                                   'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
           )
    )
    AND NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'nabex_analytics'
           AND c.relkind IN ('r','p','m','f')
           AND (
               has_table_privilege('nabex_analytics_mcp', c.oid,
                                   'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
               OR has_any_column_privilege('nabex_analytics_mcp', c.oid,
                                           'SELECT,INSERT,UPDATE,REFERENCES')
           )
    )
    AND NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'nabex_analytics'
           AND c.relkind = 'v'
           AND c.relname NOT IN (
               'client_totals', 'daily_payment_ledger', 'daily_free_usage',
               'daily_payment_reconciliation', 'daily_cash_refunds',
               'daily_token_refunds', 'daily_provider_estimates', 'daily_revenue',
               'daily_paid_generations', 'daily_provider_evidence',
               'daily_provider_usage', 'daily_provider_usage_cost_estimate', 'daily_tbank_receipts'
           )
           AND has_table_privilege('nabex_analytics_mcp', c.oid, 'SELECT')
    )
    AND NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
         WHERE rolname = 'nabex_analytics_runtime'
    )
    AND NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_database d
        CROSS JOIN LATERAL pg_catalog.aclexplode(
            coalesce(d.datacl, pg_catalog.acldefault('d', d.datdba))
        ) a
         WHERE d.datname = 'nabex_analytics_budget'
           AND a.grantee <> d.datdba AND a.privilege_type = 'CONNECT'
    )
    AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_database d
         WHERE d.datname = 'nabex_analytics_budget'
           AND NOT d.datallowconn
    );
")"
[[ "$source_ready" == "t" ]] || stop "Source-view, view-owner source access, or closed-budget-database preflight failed. No role was created."

BUDGET_OPENED=0
ROLE_CREATED=0
SUCCESS=0
PGPASS_CREATED=0
RUNTIME_PASSWORD=""
HMAC_KEY=""

cleanup() {
    result=$?
    trap - EXIT
    if [[ "$PGPASS_CREATED" == "1" ]]; then
        docker exec "$CONTAINER" rm -f "$PGPASS_FILE" >/dev/null 2>&1 || true
    fi
    if [[ "$SUCCESS" != "1" ]]; then
        if [[ "$ROLE_CREATED" == "1" ]]; then
            docker exec "$CONTAINER" psql -X -w -v ON_ERROR_STOP=1 -U "$admin" -d "$SOURCE_DB" \
                -c "REVOKE CONNECT ON DATABASE $SOURCE_DB FROM $RUNTIME_ROLE;
                    REVOKE CONNECT ON DATABASE $BUDGET_DB FROM $RUNTIME_ROLE;
                    REVOKE $PERMISSION_ROLE FROM $RUNTIME_ROLE;
                    DROP ROLE IF EXISTS $RUNTIME_ROLE;" >/dev/null 2>&1 || true
        fi
        if [[ "$BUDGET_OPENED" == "1" ]]; then
            docker exec "$CONTAINER" psql -X -w -v ON_ERROR_STOP=1 -U "$admin" -d "$SOURCE_DB" \
                -c "ALTER DATABASE $BUDGET_DB ALLOW_CONNECTIONS false;" >/dev/null 2>&1 || true
        fi
        rm -f "$ENV_FILE"
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Open only the isolated budget database after the network and schema checks.
# PUBLIC CONNECT stays revoked; only the runtime login receives an explicit grant.
control "ALTER DATABASE $BUDGET_DB ALLOW_CONNECTIONS true;" >/dev/null
BUDGET_OPENED=1

budget_ready="$(docker exec "$CONTAINER" psql -X -w -v ON_ERROR_STOP=1 -At \
    -U "$admin" -d "$BUDGET_DB" -c "
SELECT
    current_database() = 'nabex_analytics_budget'
    AND EXISTS (
        SELECT 1
          FROM pg_catalog.pg_class t
          JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
          JOIN pg_catalog.pg_roles owner_role ON owner_role.oid = t.relowner
         WHERE n.nspname = 'nabex_analytics'
           AND t.relname = 'query_access_budget'
           AND t.relkind = 'r'
           AND owner_role.rolname = 'nabex_analytics_budget_owner'
           AND NOT (owner_role.rolcanlogin OR owner_role.rolsuper
                    OR owner_role.rolbypassrls OR owner_role.rolinherit
                    OR owner_role.rolcreatedb OR owner_role.rolcreaterole OR owner_role.rolreplication)
           AND NOT EXISTS (
               SELECT 1 FROM pg_catalog.pg_auth_members m
                WHERE m.member = owner_role.oid OR m.roleid = owner_role.oid
           )
    )
    AND EXISTS (
        SELECT 1
          FROM pg_catalog.pg_proc p
          JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
          JOIN pg_catalog.pg_roles owner_role ON owner_role.oid = p.proowner
         WHERE n.nspname = 'nabex_analytics'
           AND p.oid = pg_catalog.to_regprocedure(
               'nabex_analytics.consume_query_budget(bytea,text,date,date)'
           )
           AND p.prosecdef
           AND p.proconfig @> ARRAY['search_path=pg_catalog, nabex_analytics']
           AND owner_role.rolname = 'nabex_analytics_budget_owner'
           AND NOT (owner_role.rolcanlogin OR owner_role.rolsuper
                    OR owner_role.rolbypassrls OR owner_role.rolinherit
                    OR owner_role.rolcreatedb OR owner_role.rolcreaterole OR owner_role.rolreplication)
           AND NOT EXISTS (
               SELECT 1 FROM pg_catalog.pg_auth_members m
                WHERE m.member = owner_role.oid OR m.roleid = owner_role.oid
           )
           AND has_function_privilege('nabex_analytics_mcp', p.oid, 'EXECUTE')
           AND NOT EXISTS (
               SELECT 1
                 FROM pg_catalog.aclexplode(
                     coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))
                 ) a
                WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'
           )
    )
    AND has_schema_privilege('nabex_analytics_mcp', 'nabex_analytics', 'USAGE')
    AND NOT has_schema_privilege('nabex_analytics_mcp', 'nabex_analytics', 'CREATE')
    AND NOT has_table_privilege(
        'nabex_analytics_mcp', 'nabex_analytics.query_access_budget',
        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'
    )
    AND NOT has_any_column_privilege(
        'nabex_analytics_mcp', 'nabex_analytics.query_access_budget',
        'SELECT,INSERT,UPDATE,REFERENCES'
    )
    AND NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_database d
        CROSS JOIN LATERAL pg_catalog.aclexplode(
            coalesce(d.datacl, pg_catalog.acldefault('d', d.datdba))
        ) a
        WHERE d.datname = current_database()
          AND a.grantee <> d.datdba AND a.privilege_type = 'CONNECT'
    );
")"
[[ "$budget_ready" == "t" ]] || stop "Budget database objects or privileges do not match the reviewed isolated design."

RUNTIME_PASSWORD="$(openssl rand -hex 32)"
HMAC_KEY="$(openssl rand -hex 32)"

docker exec -i "$CONTAINER" psql -X -w -v ON_ERROR_STOP=1 -U "$admin" -d "$SOURCE_DB" <<SQL
BEGIN;
DO \$runtime_preflight\$
BEGIN
    IF current_database() <> 'postgres'
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = '$RUNTIME_ROLE') THEN
        RAISE EXCEPTION 'NABEX staging runtime role already exists or the wrong database is selected';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
         WHERE rolname = '$PERMISSION_ROLE'
           AND NOT rolcanlogin AND NOT rolinherit
           AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'NABEX staging NOLOGIN permission role is missing or unsafe';
    END IF;
END
\$runtime_preflight\$;
SELECT format(
    'CREATE ROLE $RUNTIME_ROLE WITH LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 4 PASSWORD %L',
    '$RUNTIME_PASSWORD'
) \gexec
GRANT $PERMISSION_ROLE TO $RUNTIME_ROLE;
GRANT CONNECT ON DATABASE $SOURCE_DB TO $RUNTIME_ROLE;
GRANT CONNECT ON DATABASE $BUDGET_DB TO $RUNTIME_ROLE;
COMMIT;
SQL
ROLE_CREATED=1

# Test password authentication and effective permissions over loopback TCP
# from inside the PostgreSQL container. The password travels via stdin into a
# mode-0600 pgpass file, never in the command line or console output.
printf '127.0.0.1:5432:%s:%s:%s\n127.0.0.1:5432:%s:%s:%s\n' \
    "$SOURCE_DB" "$RUNTIME_ROLE" "$RUNTIME_PASSWORD" \
    "$BUDGET_DB" "$RUNTIME_ROLE" "$RUNTIME_PASSWORD" \
    | docker exec -i "$CONTAINER" sh -c "umask 077; cat > '$PGPASS_FILE'"
PGPASS_CREATED=1

metrics_test="$(docker exec -e PGPASSFILE="$PGPASS_FILE" "$CONTAINER" \
    psql -X -w -qAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$RUNTIME_ROLE" -d "$SOURCE_DB" \
    -c "SET ROLE $PERMISSION_ROLE;
        SELECT session_user = '$RUNTIME_ROLE'
           AND current_user = '$PERMISSION_ROLE'
           AND has_table_privilege(current_user, 'nabex_analytics.daily_tbank_receipts', 'SELECT')
           AND NOT has_table_privilege(current_user, 'public.bot_balance_ledger', 'SELECT')
           AND NOT has_table_privilege(current_user, 'public.nabex_tbank_orders', 'SELECT');")"
[[ "$metrics_test" == "t" ]] || stop "Runtime login failed the metrics-view-only permission test."

budget_test="$(docker exec -e PGPASSFILE="$PGPASS_FILE" "$CONTAINER" \
    psql -X -w -qAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$RUNTIME_ROLE" -d "$BUDGET_DB" \
    -c "SET ROLE $PERMISSION_ROLE;
        SELECT session_user = '$RUNTIME_ROLE'
           AND current_user = '$PERMISSION_ROLE'
           AND has_function_privilege(current_user,
               'nabex_analytics.consume_query_budget(bytea,text,date,date)', 'EXECUTE')
           AND NOT has_table_privilege(current_user, 'nabex_analytics.query_access_budget',
               'SELECT,INSERT,UPDATE,DELETE,TRUNCATE');")"
[[ "$budget_test" == "t" ]] || stop "Runtime login failed the budget-function-only permission test."

docker exec "$CONTAINER" rm -f "$PGPASS_FILE"
PGPASS_CREATED=0

cat > "$ENV_FILE" <<EOF
NABEX_ANALYTICS_MCP_LOGIN_ROLE=$RUNTIME_ROLE
NABEX_ANALYTICS_MCP_DSN=postgresql://$RUNTIME_ROLE:$RUNTIME_PASSWORD@supabase-db:5432/$SOURCE_DB?sslmode=disable
NABEX_ANALYTICS_MCP_BUDGET_DSN=postgresql://$RUNTIME_ROLE:$RUNTIME_PASSWORD@supabase-db:5432/$BUDGET_DB?sslmode=disable
NABEX_ANALYTICS_SUBJECT_HMAC_KEY=$HMAC_KEY
SUPABASE_DOCKER_NETWORK=$DOCKER_NETWORK
EOF
chmod 600 "$ENV_FILE"

SUCCESS=1
printf '%s\n' \
    "runtime_login=$RUNTIME_ROLE" \
    "permission_role=$PERMISSION_ROLE (NOLOGIN)" \
    "metrics_database=$SOURCE_DB" \
    "budget_database=$BUDGET_DB" \
    "budget_database_allow_connections=true" \
    "budget_database_public_connect=false" \
    "postgres_published_ports=loopback-only" \
    "metrics_view_test=passed" \
    "budget_function_test=passed" \
    "docker_network=$DOCKER_NETWORK" \
    "environment_file=$ENV_FILE (root-only; contains secrets)" \
    "No migrations, billing rows, customer data, main branch, or production services were changed."
