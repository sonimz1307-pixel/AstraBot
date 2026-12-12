"""Initialize and verify the dedicated synthetic Render staging database."""
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
from psycopg.conninfo import conninfo_to_dict

from analytics.staging_bootstrap import AUDIT, READER, ROOT, _migration_body, bootstrap

DATABASE = "nabex_analytics_mcp_staging_db"
LOCK_ID = 687504237190625134
PRIVACY_MIGRATION = ROOT / "sql" / "013_metric_subgroup_privacy.sql"


def _upgrade_privacy(admin):
    with admin.transaction():
        admin.execute("SET LOCAL lock_timeout = '5s'")
        admin.execute("SET LOCAL statement_timeout = '30s'")
        count = admin.execute("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = 'nabex_analytics' AND (
                (table_name = 'daily_revenue' AND column_name = 'unknown_amount_distinct_customers')
                OR (table_name = 'daily_payment_reconciliation' AND column_name IN (
                    'duplicate_distinct_customers',
                    'conflicting_amount_distinct_customers',
                    'unresolved_amount_distinct_customers'
                ))
            )
        """).fetchone()[0]
        if count == 0:
            admin.execute(_migration_body(PRIVACY_MIGRATION))
        elif count != 4:
            raise ValueError("Unexpected partial migration 013")

        audit = admin.execute((ROOT / "sql" / AUDIT).read_text(encoding="utf-8"))
        if audit.fetchall() or not audit.nextset():
            raise ValueError("Post-migration privilege audit failed")
        grants = audit.fetchall()
        if not grants or not all(row[2] for row in grants):
            raise ValueError("MCP reader lacks expected aggregate view access")
        admin.execute("SET LOCAL ROLE nabex_analytics_mcp")
        admin.execute("SELECT unknown_amount_distinct_customers FROM nabex_analytics.daily_revenue LIMIT 0")
        admin.execute("""
            SELECT duplicate_distinct_customers, conflicting_amount_distinct_customers,
                   unresolved_amount_distinct_customers
            FROM nabex_analytics.daily_payment_reconciliation LIMIT 0
        """)


USAGE_MIGRATION = ROOT / "sql" / "014_provider_generation_usage_evidence.sql"
ESTIMATE_MIGRATION = ROOT / "sql" / "016_provider_usage_list_rate_estimate.sql"
BOOTSTRAP_SERVICE_ID = "srv-dcbsb24ipgvc7384ps10"
USAGE_ACTION = "provider_usage_014_016"


def _upgrade_provider_usage(admin):
    # This runs only inside the existing, dedicated synthetic Render database.
    # Preserve the older reader and all unrelated migrations; fail on partial
    # installation rather than guessing or replacing later query-budget rules.
    with admin.transaction():
        admin.execute("SET LOCAL lock_timeout = '5s'")
        admin.execute("SET LOCAL statement_timeout = '30s'")
        if admin.execute("SELECT current_database()").fetchone()[0] != DATABASE:
            raise ValueError("Unexpected database")
        privacy_count = admin.execute("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = 'nabex_analytics' AND (
                (table_name = 'daily_revenue' AND column_name = 'unknown_amount_distinct_customers')
                OR (table_name = 'daily_payment_reconciliation' AND column_name IN (
                    'duplicate_distinct_customers', 'conflicting_amount_distinct_customers',
                    'unresolved_amount_distinct_customers'
                ))
            )
        """).fetchone()[0]
        if privacy_count != 4:
            raise ValueError("Migration 013 must already be verified")
        usage_table, usage_view, usage_fn, estimate_view, tbank_view = admin.execute("""
            SELECT to_regclass('nabex_analytics.provider_generation_usage_evidence') IS NOT NULL,
                   to_regclass('nabex_analytics.daily_provider_usage') IS NOT NULL,
                   to_regprocedure('nabex_analytics.persist_provider_generation_usage_evidence(text,text,text,numeric,text,text,timestamptz,text)') IS NOT NULL,
                   to_regclass('nabex_analytics.daily_provider_usage_cost_estimate') IS NOT NULL,
                   to_regclass('nabex_analytics.daily_tbank_receipts') IS NOT NULL
        """).fetchone()
        budget = admin.execute("""
            SELECT pg_get_constraintdef(oid) FROM pg_constraint
            WHERE conrelid = 'nabex_analytics.query_access_budget'::regclass
              AND conname = 'query_access_budget_metric_check'
        """).fetchone()
        if not budget:
            raise ValueError("Missing query-budget constraint")
        flags = (usage_table, usage_view, usage_fn, "'provider_usage'" in budget[0])
        if any(flags) and not all(flags):
            raise ValueError("Unexpected partial migration 014")
        if not all(flags) and (estimate_view or tbank_view or "'tbank_receipts'" in budget[0]):
            raise ValueError("Refusing to overwrite later migration or query-budget rules")
        if admin.execute("""
            SELECT has_schema_privilege('staging_view_owner','nabex_analytics','CREATE')
                OR has_schema_privilege('staging_evidence_owner','nabex_analytics','CREATE')
        """).fetchone()[0]:
            raise ValueError("Unexpected existing schema CREATE privileges")
        applied_014, applied_016 = not all(flags), not estimate_view
        if applied_014:
            admin.execute(_migration_body(USAGE_MIGRATION))
            admin.execute("""
                GRANT CREATE ON SCHEMA nabex_analytics TO staging_view_owner, staging_evidence_owner;
                GRANT SELECT ON nabex_analytics.provider_generation_usage_evidence TO staging_view_owner;
                GRANT SELECT, INSERT ON nabex_analytics.provider_generation_usage_evidence TO staging_evidence_owner;
                GRANT USAGE, SELECT ON SEQUENCE nabex_analytics.provider_generation_usage_evidence_usage_evidence_id_seq TO staging_evidence_owner;
                ALTER VIEW nabex_analytics.daily_provider_usage OWNER TO staging_view_owner;
                ALTER FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(text,text,text,numeric,text,text,timestamptz,text) OWNER TO staging_evidence_owner;
                REVOKE CREATE ON SCHEMA nabex_analytics FROM staging_view_owner, staging_evidence_owner;
            """)
        if applied_016:
            admin.execute(_migration_body(ESTIMATE_MIGRATION))
            admin.execute("""
                GRANT CREATE ON SCHEMA nabex_analytics TO staging_view_owner;
                ALTER VIEW nabex_analytics.daily_provider_usage_cost_estimate OWNER TO staging_view_owner;
                REVOKE CREATE ON SCHEMA nabex_analytics FROM staging_view_owner;
            """)

        # The latest audit also expects 015 (T-Bank). Do not apply 015 or grant
        # any additional permissions for it; tolerate only its explicit absence.
        audit = admin.execute((ROOT / "sql" / AUDIT).read_text(encoding="utf-8"))
        findings = audit.fetchall()
        if not tbank_view:
            findings = [row for row in findings if row != (
                "MISSING_OR_UNSAFE_VIEW", "nabex_analytics.daily_tbank_receipts is missing"
            )]
        if findings or not audit.nextset():
            raise ValueError("Provider usage privilege audit failed")
        grants = audit.fetchall()
        if not grants or not all(row[2] for row in grants if tbank_view or row[1] != "daily_tbank_receipts"):
            raise ValueError("Aggregate reader access audit failed")
        if not admin.execute("""
            SELECT has_table_privilege('nabex_analytics_mcp',
                    'nabex_analytics.daily_provider_usage_cost_estimate','SELECT')
               AND NOT has_table_privilege('nabex_analytics_mcp',
                    'nabex_analytics.provider_generation_usage_evidence','SELECT')
               AND NOT has_function_privilege('nabex_analytics_mcp',
                    'nabex_analytics.persist_provider_generation_usage_evidence(text,text,text,numeric,text,text,timestamptz,text)','EXECUTE')
        """).fetchone()[0]:
            raise ValueError("Unexpected provider usage reader privileges")
        # Confirm estimate expression and date without inventing evidence rows.
        definition = admin.execute("""
            SELECT pg_get_viewdef('nabex_analytics.daily_provider_usage_cost_estimate'::regclass)
        """).fetchone()[0]
        if not all(value in definition for value in ("0.005", "2026-12-12", "kie_credit", "total_usage")):
            raise ValueError("Unexpected provider usage estimate definition")
        admin.execute("SET LOCAL ROLE nabex_analytics_mcp")
        admin.execute("SELECT total_usage, distinct_customers FROM nabex_analytics.daily_provider_usage LIMIT 0")
        admin.execute("""
            SELECT estimated_cost_usd_list_rate, list_rate_usd_per_credit, list_rate_snapshot_date
            FROM nabex_analytics.daily_provider_usage_cost_estimate LIMIT 0
        """)
    return applied_014, applied_016, tbank_view


def provision(admin_dsn, reader_password, *, action="bootstrap", expected_host=None):
    params = conninfo_to_dict(admin_dsn)
    if params.get("dbname") != DATABASE or not params.get("host"):
        raise ValueError("Unexpected staging connection target")
    if action not in {"bootstrap", "privacy_013", USAGE_ACTION}:
        raise ValueError("Unexpected staging action")
    if action in {"privacy_013", USAGE_ACTION} and (not expected_host or params["host"] != expected_host):
        raise ValueError("Upgrade requires the expected staging host")
    if action == USAGE_ACTION and os.environ.get("RENDER_SERVICE_ID") != BOOTSTRAP_SERVICE_ID:
        raise ValueError("Usage upgrade requires the dedicated Render bootstrap service")
    params["connect_timeout"] = 5
    with psycopg.connect(**params, autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        reader_exists = admin.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)", (READER,)
        ).fetchone()[0]
        if not reader_exists:
            if action != "bootstrap":
                raise ValueError("Privacy upgrade requires an initialized staging database")
            bootstrap(admin, DATABASE, reader_password)

        with psycopg.connect(**{**params, "user": READER, "password": reader_password}) as reader:
            reader.execute("SET TRANSACTION READ ONLY")
            identity = reader.execute(
                "SELECT session_user, current_user, current_database(), "
                "has_table_privilege(current_user, 'public.bot_users', 'SELECT')"
            ).fetchone()
            if identity != (READER, READER, DATABASE, False):
                raise ValueError("Staging reader identity or grants are invalid")
            aggregate = reader.execute(
                "SELECT priced_distinct_customers, estimated_provider_usd "
                "FROM nabex_analytics.daily_provider_estimates "
                "WHERE day_msk = '2026-07-14' AND model = 'Seedance 2.5'"
            ).fetchone()
            if aggregate != (5, 1):
                raise ValueError("Staging reader could not verify the synthetic aggregate")

        if action == "privacy_013":
            _upgrade_privacy(admin)
        elif action == USAGE_ACTION:
            return _upgrade_provider_usage(admin)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/healthz":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok\n")


def main():
    admin_dsn = os.environ.pop("NABEX_STAGING_ADMIN_DSN")
    reader_password = os.environ.pop("NABEX_STAGING_READER_PASSWORD")
    action = os.environ.get("NABEX_STAGING_ACTION", "bootstrap")
    try:
        result = provision(admin_dsn, reader_password, action=action,
                  expected_host=os.environ.get("NABEX_STAGING_EXPECTED_DB_HOST"))
    except psycopg.Error as error:
        raise SystemExit(f"Staging database task failed in PostgreSQL ({error.sqlstate or 'connection error'}).") from None
    except ValueError:
        raise SystemExit("Staging database task failed its target or privilege checks.") from None
    if action == USAGE_ACTION:
        applied_014, applied_016, tbank_present = result
        print(f"Staging provider usage verified: 014={'applied' if applied_014 else 'already present'}; "
              f"016={'applied' if applied_016 else 'already present'}; "
              f"015={'present' if tbank_present else 'not applied; untouched'}. "
              "Privilege audit and aggregate reader checks passed.", flush=True)
    elif action == "privacy_013":
        print("Staging migration 013 verified. Reader privileges and aggregate view access checked.", flush=True)
    else:
        print("Synthetic staging data verified using the dedicated PostgreSQL reader login.", flush=True)
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), HealthHandler).serve_forever()


if __name__ == "__main__":
    main()
