"""Compose a staged cash statement from separately reconciled source records."""

from decimal import Decimal, InvalidOperation
from pathlib import Path

from analytics.financial_statement import statement
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.tbank_cash_import import load_tbank_cash_statement
from analytics.tbank_settlement_export import (
    load_authenticated_tbank_settlement_debits,
    load_tbank_settlement_debits,
)
from analytics.yookassa_cash_reconciliation import reconcile_yookassa_cash


def reconcile_selected_cash_statement(
    billing, staging, *, payment_ids=None, expected_refunds=None, expected_fee_ids=None,
    expected_fee_source_system=None, expected_fee_account_id=None,
    fee_period_start=None, fee_period_end=None,
    tbank_manifest_path=None, tbank_settlement_paths=None,
    tbank_signed_manifest=None, tbank_source_system=None, tbank_account_id=None,
    tbank_period_start=None, tbank_period_end=None,
    provider_invoices=None, operating_expense_entries=None, tax_entries=None, verified_scope_ref=None,
):
    """Build a statement for an explicit selection on idle read-only connections.

    Select YooKassa payment IDs, a T-Bank source, or both processors.
    Original T-Bank registers provide debit receipts and fees; refund coverage
    comes from the normalized settlement manifest.
    A caller-supplied scope reference is retained for audit traceability only;
    it is not proof of completeness. Until an independently verifiable,
    cryptographically authenticated scope attestation is implemented, the
    final cash surplus and margin remain unavailable. This is staging-only.
    """
    if verified_scope_ref is not None and not _canonical_id(verified_scope_ref):
        raise ValueError("A verified scope reference must be nonempty")
    if provider_invoices is not None and not isinstance(provider_invoices, dict):
        raise ValueError("Provider invoice selections must be a mapping")
    if payment_ids is None and (expected_refunds is not None or expected_fee_ids is not None):
        raise ValueError("YooKassa evidence requires a YooKassa payment selection")
    if tbank_manifest_path is not None and tbank_settlement_paths is not None:
        raise ValueError("Select either the T-Bank settlement manifest or original registers")
    if tbank_signed_manifest is not None and tbank_settlement_paths is None:
        raise ValueError("A signed T-Bank manifest requires original settlement register paths")
    tbank_scope = (tbank_source_system, tbank_account_id, tbank_period_start, tbank_period_end)
    if tbank_signed_manifest is not None and any(value is None for value in tbank_scope):
        raise ValueError("Signed T-Bank import requires source system, account and reporting period")
    if payment_ids is None and tbank_manifest_path is None and tbank_settlement_paths is None:
        raise ValueError("Select YooKassa payments or a T-Bank settlement source")

    expense_ids = set()
    operating_expenses = _verified_outflow_total(operating_expense_entries, expense_ids)
    taxes = _verified_outflow_total(tax_entries, expense_ids)
    cash_reports = {}
    tbank_register = None
    if payment_ids is not None:
        cash_reports["yookassa"] = reconcile_yookassa_cash(
            billing, payment_ids=payment_ids, expected_refunds=expected_refunds,
            fee_connection=staging, expected_fee_ids=expected_fee_ids,
            expected_fee_source_system=expected_fee_source_system,
            expected_fee_account_id=expected_fee_account_id,
            fee_period_start=fee_period_start, fee_period_end=fee_period_end,
        )
    if tbank_manifest_path is not None:
        cash_reports["tbank"] = load_tbank_cash_statement(billing, tbank_manifest_path)
    elif tbank_settlement_paths is not None:
        if tbank_signed_manifest is not None:
            documents = {}
            for path in tbank_settlement_paths:
                name = Path(path).name
                if name in documents:
                    raise ValueError("Duplicate T-Bank source document name")
                documents[name] = Path(path).read_bytes()
            tbank_register = load_authenticated_tbank_settlement_debits(
                billing, documents, manifest=tbank_signed_manifest,
                source_system=tbank_source_system, account_id=tbank_account_id,
                period_start=tbank_period_start, period_end=tbank_period_end,
            )
        else:
            tbank_register = load_tbank_settlement_debits(billing, tbank_settlement_paths)
        cash_reports["tbank"] = {
            "gross_receipts_rub": tbank_register["gross_receipts_rub"],
            "cash_refunds_rub": None,
            "payment_fees_rub": (tbank_register["payment_fees_rub"] if "payment_fees_rub" in tbank_register\n                                else tbank_register["bank_fees_rub"] + tbank_register["fiscalization_agent_fees_rub"]),
            "source_authenticity_verified": tbank_register.get("source_authenticity_verified") is True,
            "source_coverage_verified": tbank_register.get("source_coverage_verified") is True,
            "verification_status": tbank_register.get("verification_status", "unsigned_original_register"),
            "release_eligible": tbank_register.get("release_eligible") is True,
        }

    cash_fields = {"receipts": "gross_receipts_rub", "cash_refunds": "cash_refunds_rub",
                   "payment_fees": "payment_fees_rub"}
    recorded_fields = {
        "receipts": ("gross_receipts_rub", "gross_receipts_rub"),
        "cash_refunds": ("recorded_cash_refunds_rub", "cash_refunds_rub"),
        "payment_fees": ("recorded_payment_fees_rub", "payment_fees_rub"),
    }
    recorded_cash_by_processor = {
        processor: {
            component: report.get(recorded_key, report.get(verified_key))
            for component, (recorded_key, verified_key) in recorded_fields.items()
        }
        for processor, report in cash_reports.items()
    }
    # Diagnostic recorded amounts are deliberately separate from amounts
    # eligible for financial aggregation.
    cash_by_processor = {
        processor: {component: report.get(field) for component, field in cash_fields.items()}
        for processor, report in cash_reports.items()
    }
    for processor, report in cash_reports.items():
        if processor == "tbank" and not (
            report.get("source_authenticity_verified") is True
            and report.get("source_coverage_verified") is True
            and report.get("release_eligible") is True
        ):
            cash_by_processor[processor] = {component: None for component in cash_fields}
    # Processor-local IDs are not globally comparable: a YooKassa payment
    # and a T-Bank order may represent the same underlying customer payment.
    # Until a signed cross-processor identity map proves disjointness (or
    # supplies canonical economic-event IDs), never add processor totals.
    cross_processor_identity_verified = len(cash_reports) <= 1
    cash_totals = {}
    for component in cash_fields:
        amounts = [report[component] for report in cash_by_processor.values()]
        cash_totals[component] = (
            sum(amounts, Decimal("0.00"))
            if cross_processor_identity_verified and all(amount is not None for amount in amounts)
            else None
        )

    costs_by_provider = {}
    for provider, selection in (provider_invoices or {}).items():
        if not _canonical_id(provider) or provider != provider.lower() or not isinstance(selection, dict):
            raise ValueError("Each provider invoice selection requires a canonical provider and document list")
        summary = reconcile_imported_provider_costs(
            staging, billing, provider=provider, source_documents=selection.get("source_documents"),
            expected_entry_ids=selection.get("expected_entry_ids"),
            coverage_manifest=selection.get("coverage_manifest"),
            period_start=selection.get("period_start"),
            period_end=selection.get("period_end"),
            expected_source_system=selection.get("expected_source_system"),
            expected_account_id=selection.get("expected_account_id"),
        )
        costs_by_provider[provider] = summary["total_rub"] if (
            summary.get("invoice_verified") is True
            and summary.get("source_coverage_authenticity_verified") is True
            and summary.get("source_coverage_verified") is True
            and summary["is_reconciled"]
        ) else None
    # An empty mapping means no provider invoice scope was supplied; it
    # must not be interpreted as verified zero provider spend.
    complete_costs = bool(provider_invoices) and all(
        amount is not None for amount in costs_by_provider.values()
    )
    provider_costs = sum(costs_by_provider.values(), Decimal("0.00")) if complete_costs else None
    result = statement(**cash_totals, provider_costs=provider_costs,
                       operating_expenses=operating_expenses, taxes=taxes)
    # A nonempty caller-supplied string is not an authenticated scope proof.
    # Never publish profit or margin based on that assertion alone.
    result.update(cash_surplus_after_tax=None, cash_margin_pct=None)
    if tbank_register is not None:
        result["tbank_register"] = tbank_register
    return dict(**result, verified_scope_ref=verified_scope_ref, provider_costs_by_provider=costs_by_provider,
                cash_by_processor=cash_by_processor, recorded_cash_by_processor=recorded_cash_by_processor,
                cross_processor_identity_verified=cross_processor_identity_verified,
                cross_processor_status=("single_processor_selection" if cross_processor_identity_verified
                                        else "cross_processor_identity_unverified"))


def _verified_outflow_total(entries, seen):
    if entries is None:
        return None
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Verified expense and tax entries must be lists or tuples")
    total = Decimal("0.00")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each verified expense or tax entry must be a mapping")
        document, entry_id = entry.get("source_document"), entry.get("entry_id")
        if not _canonical_id(document) or not _canonical_id(entry_id):
            raise ValueError("Verified expense or tax requires a source document and entry ID")
        key = (document, entry_id)
        if key in seen:
            raise ValueError("Duplicate verified expense or tax entry")
        seen.add(key)
        try:
            amount = Decimal(str(entry.get("amount_rub")))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Verified expense or tax requires a nonnegative RUB amount") from None
        if not amount.is_finite() or amount < 0:
            raise ValueError("Verified expense or tax requires a nonnegative RUB amount")
        total += amount
    return total


def _canonical_id(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()
