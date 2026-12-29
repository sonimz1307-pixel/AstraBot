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

    None and an empty list are both insufficient to prove that the provider
    cost register is complete. An authenticated source manifest is required
    before a zero-cost result can be used in a profit statement.
    """
    from analytics.fx import sum_provider_costs_rub

    reconciliation = (
        None if provider_cost_entries is None
        else sum_provider_costs_rub(provider_cost_entries)
    )
    provider_costs = (
        None if reconciliation is None or not provider_cost_entries
        else reconciliation["total_rub"]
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


def statement_with_evidence_entries(*, receipts, cash_refunds, payment_fee_entries,
                                    provider_cost_entries, operating_expenses, taxes):
    """Build a statement only from complete, individually evidenced fee/cost rows.

    None or [] means source completeness is not established. An authenticated
    source manifest is required to prove a zero-cost register. Incomplete FX
    evidence makes the entire component unavailable.
    """
    from analytics.payment_fee_import import summarize_payment_fees
    from analytics.fx import sum_provider_costs_rub

    fee_reconciliation = (
        None if payment_fee_entries is None
        else summarize_payment_fees(payment_fee_entries)
    )
    provider_reconciliation = (
        None if provider_cost_entries is None
        else sum_provider_costs_rub(provider_cost_entries)
    )
    result = statement(
        receipts=receipts,
        cash_refunds=cash_refunds,
        payment_fees=(None if fee_reconciliation is None or not payment_fee_entries
                      else fee_reconciliation["total_rub"]),
        provider_costs=(None if provider_reconciliation is None or not provider_cost_entries
                        else provider_reconciliation["total_rub"]),
        operating_expenses=operating_expenses,
        taxes=taxes,
    )
    result["payment_fee_reconciliation"] = fee_reconciliation
    result["provider_cost_reconciliation"] = provider_reconciliation
    return result
