"""Read-only staging orchestration for selected model profitability evidence.

Each source reader uses its own read-only transaction. This is not a shared
snapshot or proof of coverage across reporting periods. Until independent
scope verification is implemented, this reader cannot certify contribution.
"""
from analytics.model_profitability import _money
from analytics.model_profitability_reconciliation import reconcile_model_profitability
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.token_revenue_reconciliation import reconcile_token_revenue


def read_selected_model_profitability(
    billing, staging, *, payment_ids=(), generation_entries,
    provider_invoices=None, verified_bonus_credits=(), tbank_manifest_path=None,
    payment_fee_entries=None, expected_payment_fee_ids=None,
    reporting_start_at=None, reporting_end_at=None,
):
    """Read selected evidence without assuming shared fee allocation or coverage.

    Connections must be idle and authorized for the underlying source readers.
    Source validation errors propagate rather than being converted to zero.
    Fee entries require independently verified IDs and explicit source evidence
    linking each fee to a payment, charge and model in the verified FIFO replay.
    A reporting window confines revenue, provider cost and fee matching to its debits.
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
        reporting_start_at=reporting_start_at, reporting_end_at=reporting_end_at,
    )
    fees = _verified_model_payment_fees(fifo, payment_fee_entries, expected_payment_fee_ids)
    summaries = {}
    for provider, selection in (provider_invoices or {}).items():
        coverage_manifest = selection.get("coverage_manifest")
        coverage_kwargs = {}
        if coverage_manifest is not None:
            if reporting_start_at is None or reporting_end_at is None:
                raise ValueError("Provider source coverage requires explicit reporting period boundaries")
            # Reuse the exact normalized calendar window produced by the
            # revenue reader. Do not pass datetime timestamps into the
            # document-coverage validator, whose boundaries are calendar dates.
            if "period_start" not in fifo or "period_end_exclusive" not in fifo:
                raise ValueError("Verified reporting window is unavailable for provider source coverage")
            coverage_start = fifo["period_start"]
            coverage_end = fifo["period_end_exclusive"]
            # The revenue reader preserves timezone-aware timestamps; source
            # document coverage is intentionally evaluated on calendar dates.
            if not hasattr(coverage_start, "date") or not hasattr(coverage_end, "date"):
                raise ValueError("Verified reporting window has invalid calendar boundaries")
            coverage_kwargs = {
                "coverage_manifest": coverage_manifest,
                "period_start": coverage_start.date(),
                "period_end": coverage_end.date(),
            }
        summaries[provider] = reconcile_imported_provider_costs(
            staging, billing, provider=provider,
            source_documents=selection.get("source_documents"),
            expected_entry_ids=selection.get("expected_entry_ids"),
            **coverage_kwargs,
        )
    # Compare the selected debit references, including bonus-funded jobs.
    # Refunded or failed jobs need separate classification before scope
    # certification; conservatively withhold costs on any mismatch.
    expected_refs = (set(fifo["charge_times"]) if "period_start" in fifo
                     else {entry["charge_ref"].strip() for entry in generation_entries})
    matched_refs = [
        charge_ref for summary in summaries.values()
        for charge_ref in summary.get("matched_charge_refs", [])
    ]
    generation_scope_matched = (
        bool(expected_refs) and bool(summaries)
        and all(summary.get("is_reconciled") is True
                and summary.get("invoice_verified") is True
            and summary.get("source_coverage_verified") is True
                for summary in summaries.values())
        and len(matched_refs) == len(set(matched_refs))
        and set(matched_refs) == expected_refs
    )
    result = reconcile_model_profitability(
        fifo=fifo, provider_summaries=summaries if generation_scope_matched else None,
        payment_fee_entries=fees, verified_scope_ref=None,
    )
    result["generation_scope_matched"] = generation_scope_matched
    if "period_start" in fifo:
        result.update(period_start=fifo["period_start"], period_end_exclusive=fifo["period_end_exclusive"],
                      reporting_timezone=fifo["reporting_timezone"])
    if not generation_scope_matched:
        for row in result["models"]:
            row["missing_evidence"].append("matching_generation_scope")
    return result


def _verified_model_payment_fees(fifo, entries, expected_ids):
    if expected_ids is None:
        return None
    if (not isinstance(expected_ids, (list, tuple))
            or not all(_reference(fee_id) for fee_id in expected_ids)
            or len(set(expected_ids)) != len(expected_ids)):
        raise ValueError("Expected model payment fee IDs must be unique source identifiers")
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Verified model payment fees require a list or tuple of entries")

    required = ("fee_id", "payment_id", "charge_ref", "model", "source_ref")
    fees = {}
    for entry in entries:
        if not isinstance(entry, dict) or not all(_reference(entry.get(key)) for key in required):
            raise ValueError("Model payment fee requires source, payment, charge and model references")
        fee_id = entry["fee_id"]
        if fee_id in fees:
            raise ValueError("Duplicate model payment fee ID")
        amount = _money(entry.get("amount_rub"), "model payment fee amount")
        if amount is None:
            raise ValueError("Model payment fee requires a verified RUB amount")
        fees[fee_id] = dict(entry, amount_rub=amount)
    if fees.keys() != set(expected_ids):
        raise ValueError("Model payment fee evidence does not match the independently verified IDs")
    if fifo.get("full_history_verified") is not True or fifo.get("unattributed_tokens") != 0:
        return None

    links = {(row["payment_id"], row["charge_id"], row["model"]) for row in fifo.get("allocations", ())}
    if any((row["payment_id"], row["charge_ref"], row["model"]) not in links for row in fees.values()):
        raise ValueError("Model payment fee does not match a verified FIFO payment and charge")
    return list(fees.values())


def _reference(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()
