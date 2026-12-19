"""Parse and persist provider-cost and payment-fee CSV exports.

Legacy imports remain staging-only evidence and are not release-certified.
Authenticated entry points require a trusted signed manifest, the exact
original bytes for every document in that manifest, account/source/period
binding and matching aggregate row controls before the first database write.
The caller owns the database transaction; batch callers must roll back the
transaction if any persistence operation fails.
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
    conn, *, document_contents, source_kind, parser, manifest,
    source_system, account_id, period_start, period_end, scope_attestation=None,
):
    if not isinstance(document_contents, dict) or not document_contents:
        raise ValueError("Authenticated import requires a non-empty document mapping")

    # Parse and validate the entire signed document set before the first write.
    # This permits a single manifest to cover multiple invoices/settlement
    # exports without weakening its exact document-set check.
    parsed_documents = {}
    all_entries = []
    for source_document, content in document_contents.items():
        if not isinstance(source_document, str) or not source_document or source_document != source_document.strip():
            raise ValueError("Source document names must be canonical")
        if not isinstance(content, (str, bytes)) or not content:
            raise ValueError("Original source document content is required")
        entries = parser(content)
        _validate_document_rows(entries, source_document)
        parsed_documents[source_document] = (content, entries)
        all_entries.extend(entries)

    trusted_public_keys = load_trusted_financial_manifest_public_keys()
    coverage = verify_authenticated_financial_source_coverage(
        all_entries,
        manifest=manifest,
        document_contents=document_contents,
        trusted_public_keys=trusted_public_keys,
        source_kind=source_kind,
        source_system=source_system,
        account_id=account_id,
        period_start=period_start,
        period_end=period_end,
        scope_attestation=scope_attestation,
    )
    if not coverage["manifest_authenticity_verified"] or not coverage["is_complete"]:
        raise ValueError(
            "Financial import is incomplete: authenticity or row coverage failed; persistence is blocked"
        )

    persisted_documents = []
    # Keep every document in one database transaction. A later write failure
    # must roll back earlier documents in this signed bundle as well.
    with conn.transaction():
        for source_document, (content, entries) in parsed_documents.items():
            persisted_documents.append(persist_financial_import(
                conn,
                source_kind=source_kind,
                source_document=source_document,
                raw_content=content,
                entries=entries,
                authentication={
                    "manifest": manifest,
                    "scope_attestation": scope_attestation,
                    "source_system": source_system,
                    "source_account_id": account_id,
                    "period_start": period_start,
                    "period_end_exclusive": period_end,
                    "raw_document_sha256": hashlib.sha256(
                        content if isinstance(content, bytes) else content.encode("utf-8")
                    ).hexdigest(),
                    "signature_verified_at_import": True,
                    "row_coverage_verified_at_import": True,
                    "scope_authority_attestation": scope_attestation,
                    "source_scope_authority_verified_at_import": bool(
                        coverage["source_scope_authority_verified"]
                    ),
                    "scope_authority_attestation_id": (
                        coverage.get("scope_authority") or {}
                    ).get("attestation_id"),
                },
            ))

    result = {
        "source_kind": source_kind,
        "source_documents": list(parsed_documents),
        "document_count": len(persisted_documents),
        "entry_count": sum(item["entry_count"] for item in persisted_documents),
        "inserted_count": sum(item["inserted_count"] for item in persisted_documents),
        "replayed_count": sum(item["replayed_count"] for item in persisted_documents),
        "content_sha256_by_document": {
            item["source_document"]: item["content_sha256"]
            for item in persisted_documents
        },
        "coverage": coverage,
        "authenticated": True,
        "release_eligible": bool(coverage["release_eligible"]),
    }
    # Preserve the old single-document response fields for existing callers.
    if len(persisted_documents) == 1:
        result.update(persisted_documents[0])
        result["source_documents"] = list(parsed_documents)
        result["document_count"] = 1
        result["coverage"] = coverage
        result["authenticated"] = True
        result["release_eligible"] = bool(coverage["release_eligible"])
    return result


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


def import_authenticated_provider_cost_documents_to_staging(
    conn, *, document_contents, manifest,
    source_system, account_id, period_start, period_end, scope_attestation=None,
):
    """Verify one signed manifest covering one or more provider invoice files."""
    return _authenticated_import(
        conn, document_contents=document_contents,
        source_kind="provider_cost", parser=parse_provider_cost_csv,
        manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
        scope_attestation=scope_attestation,
    )


def import_authenticated_payment_fee_documents_to_staging(
    conn, *, document_contents, manifest,
    source_system, account_id, period_start, period_end, scope_attestation=None,
):
    """Verify one signed manifest covering one or more processor-fee files."""
    return _authenticated_import(
        conn, document_contents=document_contents,
        source_kind="payment_fee", parser=parse_payment_fee_csv,
        manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
        scope_attestation=scope_attestation,
    )


def import_authenticated_provider_cost_csv_to_staging(
    conn, *, content, source_document, manifest,
    source_system, account_id, period_start, period_end, scope_attestation=None,
):
    """Compatibility wrapper for a signed manifest containing one invoice file."""
    return import_authenticated_provider_cost_documents_to_staging(
        conn, document_contents={source_document: content}, manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
        scope_attestation=scope_attestation,
    )


def import_authenticated_payment_fee_csv_to_staging(
    conn, *, content, source_document, manifest,
    source_system, account_id, period_start, period_end, scope_attestation=None,
):
    """Compatibility wrapper for a signed manifest containing one fee file."""
    return import_authenticated_payment_fee_documents_to_staging(
        conn, document_contents={source_document: content}, manifest=manifest,
        source_system=source_system, account_id=account_id,
        period_start=period_start, period_end=period_end,
        scope_attestation=scope_attestation,
    )
