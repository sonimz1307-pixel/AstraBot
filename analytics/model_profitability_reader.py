"""Read-only staging orchestration for selected model profitability evidence.

Each source reader uses its own read-only transaction. This is not a shared
snapshot or proof of coverage across reporting periods. Until independent
scope verification is implemented, this reader cannot certify contribution.
"""
from analytics.model_profitability_reconciliation import reconcile_model_profitability
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.token_revenue_reconciliation import reconcile_token_revenue


def read_selected_model_profitability(
    billing, staging, *, payment_ids=(), generation_entries,
    provider_invoices=None, verified_bonus_credits=(), tbank_manifest_path=None,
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
    fifo = reconcile_token_revenue(
        billing, payment_ids=payment_ids, generation_entries=generation_entries,
        replay_full_history=True, verified_bonus_credits=verified_bonus_credits,
        tbank_manifest_path=tbank_manifest_path,
    )
    summaries = {
        provider: reconcile_imported_provider_costs(
            staging, billing, provider=provider,
            source_documents=selection.get("source_documents"),
            expected_entry_ids=selection.get("expected_entry_ids"),
        )
        for provider, selection in (provider_invoices or {}).items()
    }
    # Compare the selected debit references, including bonus-funded jobs.
    # Refunded or failed jobs need separate classification before scope
    # certification; conservatively withhold costs on any mismatch.
    expected_refs = {entry["charge_ref"].strip() for entry in generation_entries}
    matched_refs = [
        charge_ref for summary in summaries.values()
        for charge_ref in summary.get("matched_charge_refs", [])
    ]
    generation_scope_matched = (
        bool(expected_refs) and bool(summaries)
        and all(summary.get("is_reconciled") is True
                and summary.get("invoice_verified") is True
                for summary in summaries.values())
        and len(matched_refs) == len(set(matched_refs))
        and set(matched_refs) == expected_refs
    )
    result = reconcile_model_profitability(
        fifo=fifo, provider_summaries=summaries if generation_scope_matched else None,
        payment_fee_entries=None, verified_scope_ref=None,
    )
    result["generation_scope_matched"] = generation_scope_matched
    if not generation_scope_matched:
        for row in result["models"]:
            row["missing_evidence"].append("matching_generation_scope")
    return result
