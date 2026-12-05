"""Cash-basis reconciliation, not accrual accounting.
Inputs must be reconciled totals in RUB, not estimates or token quantities.
None denotes unavailable evidence; explicit zero denotes verified absence.
"""
from decimal import Decimal, InvalidOperation


def statement(*, receipts, cash_refunds, payment_fees, provider_costs,
              operating_expenses, taxes):
    values = locals().copy()
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool):
            raise ValueError("Invalid monetary amount")
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Invalid monetary amount") from None
        if not number.is_finite() or number < 0:
            raise ValueError("Invalid monetary amount")
        values[key] = number

    missing = [key for key, value in values.items() if value is None]
    net = (
        None
        if any(values[key] is None for key in ("receipts", "cash_refunds"))
        else values["receipts"] - values["cash_refunds"]
    )
    profit = (
        None
        if missing
        else net - sum(
            values[key]
            for key in ("payment_fees", "provider_costs", "operating_expenses", "taxes")
        )
    )
    return {
        **values,
        "net_receipts": net,
        "cash_surplus_after_tax": profit,
        "cash_margin_pct": profit / net * 100 if profit is not None and net > 0 else None,
        "missing": missing,
    }


def statement_with_provider_entries(*, receipts, cash_refunds, payment_fees,
                                    provider_cost_entries, operating_expenses, taxes):
    """Build a RUB cash statement from individually evidenced provider costs.

    None means the provider-cost source was not supplied; an empty list means
    the source was checked and confirmed to contain no entries.
    """
    from analytics.fx import sum_provider_costs_rub

    reconciliation = (
        None if provider_cost_entries is None
        else sum_provider_costs_rub(provider_cost_entries)
    )
    provider_costs = (
        None if reconciliation is None else reconciliation["total_rub"]
    )
    result = statement(
        receipts=receipts,
        cash_refunds=cash_refunds,
        payment_fees=payment_fees,
        provider_costs=provider_costs,
        operating_expenses=operating_expenses,
        taxes=taxes,
    )
    result["provider_cost_reconciliation"] = reconciliation
    return result
