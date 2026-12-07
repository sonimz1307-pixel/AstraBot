"""Read-only staging orchestration for selected model profitability evidence.

Each source reader uses its own read-only transaction. This is not a shared
snapshot or proof of coverage across reporting periods. Until independent
scope verification is implemented, this reader cannot certify contribution.
"""
from analytics.model_profitability_reconciliation import reconcile_model_profitability
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.token_revenue_reconciliation import reconcile_yookassa_token_revenue


def read_selected_model_profitability(
    billing, staging, *, payment_ids, generation_entries,
    provider_invoices=None, verified_bonus_credits=(),
):
    """Read selected evidence without assuming shared fee allocation or coverage.

    Connections must be idle and authorized for the underlying source readers.
    Source validation errors propagate rather than being converted to zero.
    The return value is for internal staging use, not remote MCP or admin API.
    """
    if provider_invoices is not None and not isinstance(provider_invoices, dict):
        raise ValueError("Provider invoice selections must be a mapping")
    for provider, selection in (provider_invoices or {}).items():
        if (not isinstance(provider, str) or not provider or provider != provider.strip()
                or provider != provider.lower() or not isinstance(selection, dict)):
            raise ValueError("Expected canonical provider invoice selection")
    fifo = reconcile_yookassa_token_revenue(
        billing, payment_ids=payment_ids, generation_entries=generation_entries,
        replay_full_history=True, verified_bonus_credits=verified_bonus_credits,
    )
    summaries = {
        provider: reconcile_imported_provider_costs(
            staging, billing, provider=provider,
            source_documents=selection.get("source_documents"),
            expected_entry_ids=selection.get("expected_entry_ids"),
        )
        for provider, selection in (provider_invoices or {}).items()
    }
    return reconcile_model_profitability(
        fifo=fifo, provider_summaries=summaries,
        payment_fee_entries=None, verified_scope_ref=None,
    )
