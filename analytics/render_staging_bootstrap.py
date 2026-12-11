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


def provision(admin_dsn, reader_password, *, action="bootstrap", expected_host=None):
    params = conninfo_to_dict(admin_dsn)
    if params.get("dbname") != DATABASE or not params.get("host"):
        raise ValueError("Unexpected staging connection target")
    if action not in {"bootstrap", "privacy_013"}:
        raise ValueError("Unexpected staging action")
    if action == "privacy_013" and (not expected_host or params["host"] != expected_host):
        raise ValueError("Privacy upgrade requires the expected staging host")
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
        provision(admin_dsn, reader_password, action=action,
                  expected_host=os.environ.get("NABEX_STAGING_EXPECTED_DB_HOST"))
    except psycopg.Error as error:
        raise SystemExit(f"Staging database task failed in PostgreSQL ({error.sqlstate or 'connection error'}).") from None
    except ValueError:
        raise SystemExit("Staging database task failed its target or privilege checks.") from None
    if action == "privacy_013":
        print("Staging migration 013 verified. Reader privileges and aggregate view access checked.", flush=True)
    else:
        print("Synthetic staging data verified using the dedicated PostgreSQL reader login.", flush=True)
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), HealthHandler).serve_forever()


if __name__ == "__main__":
    main()
