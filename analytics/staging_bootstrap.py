"""Provision one empty, isolated NABEX staging database with synthetic data."""
import argparse
from getpass import getpass
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent
READER = "nabex_analytics_mcp"
AUDIT = "010_privilege_audit.sql"

TBANK_SOURCE_FIXTURE = """
CREATE TABLE public.nabex_tbank_orders (
    id uuid PRIMARY KEY, terminal_key text NOT NULL, bank_payment_id text NOT NULL,
    user_id bigint NOT NULL, amount_kopecks bigint NOT NULL, tokens integer NOT NULL,
    plan_code text, state text NOT NULL, applied_at timestamptz,
    UNIQUE (terminal_key, bank_payment_id)
);
"""

SOURCE_FIXTURE = """
CREATE TABLE public.bot_users (telegram_user_id bigint);
CREATE TABLE public.workspace_accounts (id bigint PRIMARY KEY, telegram_user_id bigint);
CREATE TABLE public.bot_balance_ledger (
    id bigint PRIMARY KEY, created_at timestamptz NOT NULL, delta_tokens integer NOT NULL,
    reason text NOT NULL, meta jsonb, ref_id text, telegram_user_id bigint
);
CREATE TABLE public.free_usage_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL, status text NOT NULL,
    telegram_user_id bigint, workspace_account_id bigint
);
CREATE TABLE public.yookassa_payment_intents (
    payment_id text PRIMARY KEY, user_id bigint, amount_rub numeric,
    state text, provider_status text, metadata jsonb
);
INSERT INTO public.bot_users (telegram_user_id) SELECT 900000 + n FROM generate_series(1, 5) AS n;
INSERT INTO public.bot_balance_ledger (
    id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id
)
SELECT n, '2026-07-14 10:00Z'::timestamptz, -1, 'seedance25_video',
       '{"provider_cost_usd":"0.2"}'::jsonb, 'staging-fixture-' || n, 900000 + n
  FROM generate_series(1, 5) AS n;
"""

OWNER_GRANTS = """
GRANT CREATE, USAGE ON SCHEMA nabex_analytics TO staging_view_owner,
    staging_budget_owner, staging_evidence_owner, staging_import_owner;
GRANT SELECT ON public.bot_users, public.workspace_accounts, public.bot_balance_ledger,
    public.free_usage_events, public.yookassa_payment_intents, public.yookassa_refunds,
    nabex_analytics.provider_generation_evidence,
    nabex_analytics.provider_generation_status_events,
    nabex_analytics.provider_generation_usage_evidence TO staging_view_owner;
GRANT SELECT (id, bank_payment_id, user_id, amount_kopecks, tokens, plan_code, state, applied_at)
    ON public.nabex_tbank_orders TO staging_view_owner;
GRANT SELECT, INSERT, DELETE ON nabex_analytics.query_access_budget TO staging_budget_owner;
GRANT SELECT, INSERT ON nabex_analytics.provider_generation_evidence,
    nabex_analytics.provider_generation_status_events,
    nabex_analytics.provider_generation_usage_evidence TO staging_evidence_owner;
GRANT USAGE, SELECT ON SEQUENCE nabex_analytics.provider_generation_usage_evidence_usage_evidence_id_seq
    TO staging_evidence_owner;
GRANT SELECT, INSERT ON nabex_analytics.financial_import_documents,
    nabex_analytics.financial_import_entries TO staging_import_owner;
ALTER FUNCTION nabex_analytics.consume_query_budget(bytea,text,date,date) OWNER TO staging_budget_owner;
ALTER FUNCTION nabex_analytics.persist_provider_generation_evidence(
    text,text,text,text,text,text,timestamptz,text,timestamptz,text
) OWNER TO staging_evidence_owner;
ALTER FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(
    text,text,text,numeric,text,text,timestamptz,text
) OWNER TO staging_evidence_owner;
ALTER FUNCTION nabex_analytics.persist_financial_import_entry(text,text,text,text,jsonb)
    OWNER TO staging_import_owner;
"""

OWNERS = ("staging_view_owner", "staging_budget_owner", "staging_evidence_owner", "staging_import_owner")
FIXTURE_ROLES = ("anon", "authenticated", "service_role", *OWNERS)


def _migration_body(path):
    source = path.read_text(encoding="utf-8")
    match = re.fullmatch(r"(?:[ \t]*(?:--[^\n]*)?\n)*BEGIN;\n(.*)\nCOMMIT;\s*", source, re.DOTALL)
    if not match:
        raise ValueError(f"{path.name} must be wrapped in BEGIN/COMMIT")
    body = match[1]
    if re.search(r"^[ \t]*(BEGIN|COMMIT|ROLLBACK);[ \t]*$", body, re.MULTILINE | re.IGNORECASE):
        raise ValueError(f"{path.name} contains nested transaction control")
    return body


def bootstrap(connection, database, reader_password):
    with connection.transaction():
        if connection.execute("SELECT current_database()").fetchone()[0] != database:
            raise ValueError("Connected database does not match --database")
        if connection.execute("""
            SELECT to_regnamespace('nabex_analytics') IS NOT NULL OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
            )
        """).fetchone()[0]:
            raise ValueError("Staging bootstrap requires an empty database")
        if connection.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = ANY(%s))",
                              (list((*FIXTURE_ROLES, READER)),)).fetchone()[0]:
            raise ValueError("Staging bootstrap requires a dedicated PostgreSQL instance")

        for role in FIXTURE_ROLES:
            connection.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(role)))
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
            sql.Identifier(READER), sql.Literal(reader_password)
        ))
        for role in (*OWNERS, READER):
            connection.execute(sql.SQL("GRANT {} TO CURRENT_USER WITH SET TRUE").format(sql.Identifier(role)))

        connection.execute(SOURCE_FIXTURE)
        connection.execute(TBANK_SOURCE_FIXTURE)
        source_findings = connection.execute((ROOT / "source_schema_preflight.sql").read_text(
            encoding="utf-8"
        )).fetchall()
        if source_findings:
            raise ValueError(f"Source schema preflight reported {len(source_findings)} findings")
        for path in sorted((ROOT / "sql").glob("*.sql")):
            if path.name != AUDIT:
                connection.execute(_migration_body(path))
        connection.execute(OWNER_GRANTS)
        views = connection.execute("""
            SELECT viewname FROM pg_views WHERE schemaname='nabex_analytics' ORDER BY viewname
        """).fetchall()
        for (view,) in views:
            connection.execute(sql.SQL("ALTER VIEW {} OWNER TO staging_view_owner").format(
                sql.Identifier("nabex_analytics", view)
            ))
        connection.execute("""
            REVOKE CREATE ON SCHEMA nabex_analytics FROM staging_view_owner,
                staging_budget_owner, staging_evidence_owner, staging_import_owner
        """)

        audit = connection.execute((ROOT / "sql" / AUDIT).read_text(encoding="utf-8"))
        findings = audit.fetchall()
        if findings:
            codes = ", ".join(sorted({row[0] for row in findings}))
            raise ValueError(f"Privilege audit reported {len(findings)} findings ({codes})")
        if not audit.nextset():
            raise ValueError("Privilege audit did not return the expected view-access report")
        permissions = audit.fetchall()
        if len(permissions) != len(views) or not all(row[2] for row in permissions):
            raise ValueError("MCP login lacks access to expected aggregate views")

        connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(READER)))
        report = connection.execute("""
            SELECT priced_distinct_customers, estimated_provider_usd
              FROM nabex_analytics.daily_provider_estimates
             WHERE day_msk='2026-07-14' AND model='Seedance 2.5'
        """).fetchone()
        if report != (5, 1):
            raise ValueError("Staging aggregate does not match the synthetic fixture")
        budget_sql = "SELECT nabex_analytics.consume_query_budget(%s,%s,%s,%s)"
        parameters = (b"\x00" * 32, "provider_estimates", "2026-07-14", "2026-07-15")
        connection.execute("SAVEPOINT verify_budget")
        first = connection.execute(budget_sql, parameters).fetchone()
        second = connection.execute(budget_sql, parameters).fetchone()
        connection.execute("ROLLBACK TO SAVEPOINT verify_budget")
        if (first, second) != ((True,), (False,)):
            raise ValueError("Staging query-budget check failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Exact name of the empty staging database")
    args = parser.parse_args()
    dsn = getpass("Staging administrator DSN: ")
    reader_password = getpass("New nabex_analytics_mcp password: ")
    if not dsn.strip() or not reader_password:
        parser.error("Both values are required")
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            bootstrap(conn, args.database, reader_password)
    except ValueError as error:
        print(f"Staging bootstrap stopped: {error}", file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"Staging bootstrap stopped at PostgreSQL ({error.sqlstate or 'connection error'}).",
              file=sys.stderr)
        return 1
    print("Staging fixture applied. Source preflight, privilege audit, aggregate and budget checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
