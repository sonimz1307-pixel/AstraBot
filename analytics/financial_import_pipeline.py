"""Parse and persist provider-cost and payment-fee CSV exports.

Legacy imports remain staging-only evidence and are not release-certified.
Authenticated entry points require a trusted signed manifest, exact original
document bytes, account/source/period binding and matching row controls before
the first database write. The caller owns the database transaction.
"""
import hashlib

from analytics.payment_fee_import import parse_payment_fee_csv
from analytics.provider_cost_import import parse_provider_cost_csv
from analytics.financial_import_store import persist_financial_import
from analytics.authenticated_financial_source_coverage import (
    verify_authenticated_financial_source_coverage,
)
from analytics.financial_manifest_authenticity import (
    load_trusted_financial_manifest_public_keys,
)


def _validate_document_rows(entries, source_document):
    if not isinstance(source_document, str) or not source_document.strip():
        raise ValueError("source_document is required")
    if not entries:
        raise ValueError("Financial import contains no entries")
    if any(row.get("source_document") != source_document for row in entries):
        raise ValueError("CSV source_document values must match the import document")


def _authenticated_import(
    conn, *, content, source_document, source_kind, parser, manifest,
    source_system, account_id, period_start, period_end,
):
    trusted_public_keys = load_trusted_financial_manifest_public_keys()
    entries = parser(content)
    _validate_document_rows(entries, source_document)
    coverage = verify_authenticated_financial_source_coverage(
        entries,
        manifest=manifest,
        document_contents={source_document: content},
        trusted_public_keys=trusted_public_keys,
        source_kind=source_kind,
        source_system=source_system,
        account_id=account_id,
        period_start=period_start,
        period_end=period_end,
    )
    if not coverage["manifest_authenticity_verified"] or not coverage["is_complete"]:
        raise ValueError(
            "Financial import is incomplete: authenticity or row coverage failed; persistence is blocked"
        )
    persisted = persist_financial_import(
        conn,
        source_kind=source_kind,
        source_document=source_document,
        raw_content=content,
        entries=entries,
        authentication={
            "manifest": manifest,
            "source_system": source_system,
            "source_account_id": account_id,
            "period_start": period_start,
            "period_end_exclusive": period_end,
            "raw_document_sha256": hashlib.sha256(content if isinstance(content, bytes) else content.encode("utf-8")).hexdigest(),
            "signature_verified_at_import": True,
            "row_coverage_verified_at_import": True,
        },
    )
    return {
        **persisted,
        "coverage": coverage,
        "authenticated": True,
        "release_eligible": bool(coverage["release_eligible"]),
    }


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


def import_authenticated_provider_cost_csv_to_staging(
    conn, *, content, source_document, manifest,
    source_system, account_id, period_start, period_end,
):
    """Verify signed provider invoice provenance and coverage before writing."""
    return _authenticated_import(
        conn, content=content, source_document=source_document,
        source_kind="provider_cost", parser=parse_provider_cost_csv,
        manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
    )


def import_authenticated_payment_fee_csv_to_staging(
    conn, *, content, source_document, manifest,
    source_system, account_id, period_start, period_end,
):
    """Verify signed processor-fee provenance and coverage before writing."""
    return _authenticated_import(
        conn, content=content, source_document=source_document,
        source_kind="payment_fee", parser=parse_payment_fee_csv,
        manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
    )
