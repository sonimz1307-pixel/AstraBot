"""Initialize and verify the dedicated synthetic Render staging database."""
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
from psycopg.conninfo import conninfo_to_dict

from analytics.staging_bootstrap import READER, bootstrap

DATABASE = "nabex_analytics_mcp_staging_db"
LOCK_ID = 687504237190625134


def provision(admin_dsn, reader_password):
    params = conninfo_to_dict(admin_dsn)
    if params.get("dbname") != DATABASE or not params.get("host"):
        raise ValueError("Unexpected staging connection target")
    params["connect_timeout"] = 5
    with psycopg.connect(**params, autocommit=True) as admin:
        admin.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        reader_exists = admin.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s)", (READER,)
        ).fetchone()[0]
        if not reader_exists:
            bootstrap(admin, DATABASE, reader_password)

        params.update(user=READER, password=reader_password)
        with psycopg.connect(**params) as reader:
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
    try:
        provision(admin_dsn, reader_password)
    except psycopg.Error as error:
        raise SystemExit(f"Staging bootstrap failed in PostgreSQL ({error.sqlstate or 'connection error'}).") from None
    except ValueError:
        raise SystemExit("Staging bootstrap failed its database or privilege checks.") from None
    print("Synthetic staging data verified using the dedicated PostgreSQL reader login.", flush=True)
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8000"))), HealthHandler).serve_forever()


if __name__ == "__main__":
    main()
