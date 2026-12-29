"""Staging-only composition of FIFO revenue and reconciled provider costs.

The caller must independently verify a common reporting scope, including
cash refunds, all relevant providers and model-attributed payment fees.
This adapter does not read or write databases or expose an HTTP/MCP metric.
"""
from decimal import Decimal
from analytics.model_profitability import calculate_model_profitability, _money


def reconcile_model_profitability(*, fifo, provider_summaries,
                                  payment_fee_entries=None, verified_scope_ref=None):
    if verified_scope_ref is not None and (
        not isinstance(verified_scope_ref, str) or not verified_scope_ref.strip()
        or verified_scope_ref != verified_scope_ref.strip()
    ):
        raise ValueError("Invalid verified scope reference")

    history_verified = fifo is not None and fifo.get("full_history_verified") is True
    revenue = None
    if fifo is not None:
        if fifo.get("policy") != "fifo_paid_token_consumption":
            raise ValueError("Expected FIFO revenue attribution")
        revenue = [
            {"revenue_id": "fifo:" + row["model"], "model": row["model"],
             "amount_rub": None if not history_verified or row["unattributed_tokens"] else row["attributed_revenue_rub"]}
            for row in fifo["models"]
        ]

    costs = None
    if provider_summaries:
        costs = []
        complete = True
        for provider, summary in provider_summaries.items():
            verified = (summary.get("is_reconciled") is True
                        and summary.get("invoice_verified") is True
                        and summary.get("total_rub") is not None)
            if verified:
                amounts = [_money(row["total_rub"], "provider model total")
                           for row in summary["by_model"]]
                verified = (
                    all(amount is not None for amount in amounts)
                    and sum(amounts, Decimal("0")) ==
                    _money(summary["total_rub"], "provider total")
                )
            complete = complete and verified
            for row in summary["by_model"]:
                costs.append({
                    "entry_id": provider + ":" + row["model"],
                    "model": row["model"],
                    "amount_rub": row["total_rub"] if verified else None,
                })
        # A missing line can belong to any model; do not report partial costs.
        if not complete:
            for row in costs:
                row["amount_rub"] = None

    result = calculate_model_profitability(
        revenue_entries=revenue, provider_cost_entries=costs,
        payment_fee_entries=payment_fee_entries,
    )
    for row in result["models"]:
        # A caller-supplied reference is audit metadata, not proof that all
        # payment, refund, provider and fee sources share a complete scope.
        # No trusted cross-source scope attestation is wired into this adapter.
        row["missing_evidence"].append("verified_reporting_scope")
        if not history_verified or fifo.get("unattributed_tokens") != 0:
            row["missing_evidence"].append("complete_fifo_history")
        if not provider_summaries or not complete:
            row["missing_evidence"].append("complete_provider_scope")
        if row["missing_evidence"]:
            row.update(is_complete=False, contribution_rub=None, margin_pct=None)
    return dict(result, verified_scope_ref=verified_scope_ref)
