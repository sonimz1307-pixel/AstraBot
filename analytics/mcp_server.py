"""Local stdio MCP prototype. Never expose this transport publicly."""
import os
from datetime import date
from analytics.reader import read_metrics
from analytics.economics import read_financial_metrics

METRICS = frozenset({"payments", "free_usage", "payment_reconciliation",
                     "token_refunds", "provider_estimates", "paid_generations", "provider_evidence", "provider_usage", "cash_refunds", "revenue", "tbank_receipts"})

def query(metric, start=None, end=None, *, connect=None):
    if metric == "clients":
        if start is not None or end is not None:
            raise ValueError("Snapshot does not accept dates")
    elif metric in METRICS:
        start, end = date.fromisoformat(start), date.fromisoformat(end)
        if not 1 <= (end-start).days <= 31:
            raise ValueError("Period must be 1–31 days")
    else:
        raise ValueError("Unsupported metric")
    if connect is None:
        import psycopg
        connect = lambda: psycopg.connect(os.environ["NABEX_ANALYTICS_DSN"],
                                          connect_timeout=5)
    try:
        with connect() as conn:
            if metric in {"clients", "payments", "free_usage"}:
                return read_metrics(conn, metric, start, end)
            return read_financial_metrics(conn, metric, start, end)
    except Exception:
        raise RuntimeError("Analytics unavailable") from None

def main():
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("NABEX Analytics")
    @server.tool()
    def get_clients() -> list[dict]:
        """Aggregate current client counts."""
        return query("clients")
    @server.tool()
    def get_metrics(metric: str, start: str, end: str) -> list[dict]:
        """Aggregate Moscow dates, end exclusive. Metrics: payments (daily aggregate ledger view; no individual payment records),
        free_usage, payment_reconciliation (recorded gross receipts, not net revenue),
        token_refunds, provider_estimates (not invoices), paid_generations (charge events),\n        revenue (recorded and estimated amounts are separate), provider_evidence (aggregate latest task status; no task identifiers), provider_usage (aggregate provider-reported native usage units; not USD/RUB cost),
        tbank_receipts (confirmed gross RUB receipts before refunds and fees)."""
        return query(metric, start, end)
    server.run(transport="stdio")

if __name__ == "__main__":
    main()
