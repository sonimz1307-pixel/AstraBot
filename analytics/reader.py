"""Standalone read-only analytics data access; no admin credentials."""
from datetime import date, timedelta
from typing import Any

QUERIES = {
    "clients": "SELECT * FROM nabex_analytics.client_totals",
    "payments": "SELECT * FROM nabex_analytics.daily_payment_ledger WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, reason",
    "free_usage": "SELECT * FROM nabex_analytics.daily_free_usage WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk",
}


def read_metrics(connection: Any, metric: str, start: date | None = None,
                 end: date | None = None) -> list[dict]:
    if metric not in QUERIES:
        raise ValueError("Unknown metric")
    if metric == "clients":
        if start is not None or end is not None:
            raise ValueError("Client totals are a current snapshot")
        params = ()
    else:
        if type(start) is not date or type(end) is not date:
            raise ValueError("Dates required")
        if not timedelta(0) < end - start <= timedelta(days=366):
            raise ValueError("Period must be 1–366 days; end exclusive")
        params = (start, end)
    # Caller supplies a fresh psycopg connection using the restricted DB role.
    with connection.transaction():
        with connection.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute(QUERIES[metric], params)
            columns = [col.name for col in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]
