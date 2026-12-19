"""Scenario economics, not booked revenue or actual provider invoices."""
from decimal import Decimal, InvalidOperation


def model_economics(tokens, events, rub_per_token, rub_per_event):
    if type(tokens) is not int or type(events) is not int or min(tokens, events) < 0:
        raise ValueError("Nonnegative integer counts required")

    def rate(value):
        if value is None:
            return None
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Invalid rate") from None
        if not result.is_finite() or result < 0:
            raise ValueError("Invalid rate")
        return result

    price, cost = rate(rub_per_token), rate(rub_per_event)
    value = tokens * price if price is not None else None
    expense = events * cost if cost is not None else None
    profit = value - expense if value is not None and expense is not None else None
    return {
        "estimated_value_rub": value,
        "estimated_cost_rub": expense,
        "estimated_contribution_rub": profit,
        "estimated_margin_pct": profit / value * 100 if profit is not None and value else None,
    }


def read_financial_metrics(connection, metric, start, end):
    # Fixed allowlist; reuse reader transaction and date validation without
    # changing the global query map.
    from datetime import date, timedelta

    queries = {
        "tbank_receipts": "SELECT day_msk, payment_count, gross_receipts_rub, distinct_customers FROM nabex_analytics.daily_tbank_receipts WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk",
        "payment_reconciliation": "SELECT * FROM nabex_analytics.daily_payment_reconciliation WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk",
        "cash_refunds": "SELECT * FROM nabex_analytics.daily_cash_refunds WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, shop_account",
        "token_refunds": "SELECT * FROM nabex_analytics.daily_token_refunds WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk",
        "provider_estimates": "SELECT * FROM nabex_analytics.daily_provider_estimates WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, model",
        "revenue": "SELECT * FROM nabex_analytics.daily_revenue WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, reason",
        "paid_generations": "SELECT * FROM nabex_analytics.daily_paid_generations WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, model",
        "provider_evidence": "SELECT * FROM nabex_analytics.daily_provider_evidence WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, provider, model, status",
        "provider_usage": "SELECT * FROM nabex_analytics.daily_provider_usage_cost_estimate WHERE day_msk >= %s AND day_msk < %s ORDER BY day_msk, provider, model, resolution, usage_unit",
    }
    if metric not in queries or type(start) is not date or type(end) is not date:
        raise ValueError("Invalid metric or dates")
    if not timedelta(0) < end - start <= timedelta(days=366):
        raise ValueError("Invalid period")
    with connection.transaction():
        with connection.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute(queries[metric], (start, end))
            columns = [col.name for col in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]
