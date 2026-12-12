"""Parse and persist provider-cost and payment-fee CSV exports.

This explicit staging pipeline composes the existing pure CSV parsers with the
append-only evidence store. The caller supplies raw CSV text and a connection
to the isolated analytics staging database; this module never opens connections
or accesses provider/payment APIs.
"""
from analytics.payment_fee_import import parse_payment_fee_csv
from analytics.provider_cost_import import parse_provider_cost_csv
from analytics.financial_import_store import persist_financial_import


def _validate_document_rows(entries, source_document):
    if not isinstance(source_document, str) or not source_document.strip():
        raise ValueError("source_document is required")
    if not entries:
        raise ValueError("Financial import contains no entries")
    if any(row.get("source_document") != source_document for row in entries):
        raise ValueError("CSV source_document values must match the import document")


def import_provider_cost_csv_to_staging(conn, *, content, source_document):
    """Parse provider invoice rows and persist them to isolated staging."""
    entries = parse_provider_cost_csv(content)
    _validate_document_rows(entries, source_document)
    return persist_financial_import(
        conn, source_kind="provider_cost", source_document=source_document,
        raw_content=content, entries=entries,
    )


def import_payment_fee_csv_to_staging(conn, *, content, source_document):
    """Parse payment-fee rows and persist them to isolated staging."""
    entries = parse_payment_fee_csv(content)
    _validate_document_rows(entries, source_document)
    return persist_financial_import(
        conn, source_kind="payment_fee", source_document=source_document,
        raw_content=content, entries=entries,
    )
