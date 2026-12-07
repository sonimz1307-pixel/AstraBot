"""Compose a staged cash statement from separately reconciled source records."""

from decimal import Decimal, InvalidOperation

from analytics.financial_statement import statement
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.yookassa_cash_reconciliation import reconcile_yookassa_cash


def reconcile_selected_cash_statement(
    billing, staging, *, payment_ids, expected_refunds=None, expected_fee_ids=None,
    provider_invoices=None, operating_expense_entries=None, tax_entries=None, verified_scope_ref=None,
):
    """Build a statement for an explicit selection on idle read-only connections.

    A scope reference attests that the caller independently verified coverage
    and timing for the same cash reporting scope, including settlement of the
    selected provider invoices. Without it, components are visible but the
    cash surplus and margin are unavailable. This is a staging reconciliation.
    """
    if verified_scope_ref is not None and not _canonical_id(verified_scope_ref):
        raise ValueError("A verified scope reference must be nonempty")
    if provider_invoices is not None and not isinstance(provider_invoices, dict):
        raise ValueError("Provider invoice selections must be a mapping")

    expense_ids = set()
    operating_expenses = _verified_outflow_total(operating_expense_entries, expense_ids)
    taxes = _verified_outflow_total(tax_entries, expense_ids)
    cash = reconcile_yookassa_cash(billing, payment_ids=payment_ids, expected_refunds=expected_refunds,
                                   fee_connection=staging, expected_fee_ids=expected_fee_ids)

    costs_by_provider = {}
    for provider, selection in (provider_invoices or {}).items():
        if not _canonical_id(provider) or provider != provider.lower() or not isinstance(selection, dict):
            raise ValueError("Each provider invoice selection requires a canonical provider and document list")
        summary = reconcile_imported_provider_costs(
            staging, billing, provider=provider, source_documents=selection.get("source_documents"),
            expected_entry_ids=selection.get("expected_entry_ids"),
        )
        costs_by_provider[provider] = summary["total_rub"] if summary["is_reconciled"] else None
    # An empty mapping means no provider invoice scope was supplied; it
    # must not be interpreted as verified zero provider spend.
    complete_costs = bool(provider_invoices) and all(
        amount is not None for amount in costs_by_provider.values()
    )
    provider_costs = sum(costs_by_provider.values(), Decimal("0.00")) if complete_costs else None
    result = statement(receipts=cash["gross_receipts_rub"], cash_refunds=cash["cash_refunds_rub"],
                       payment_fees=cash.get("payment_fees_rub"), provider_costs=provider_costs,
                       operating_expenses=operating_expenses, taxes=taxes)
    if verified_scope_ref is None:
        result.update(cash_surplus_after_tax=None, cash_margin_pct=None)
    return dict(**result, verified_scope_ref=verified_scope_ref, provider_costs_by_provider=costs_by_provider)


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
