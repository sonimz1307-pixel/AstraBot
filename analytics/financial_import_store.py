"""Append-only persistence for normalized financial import evidence.

The caller supplies the raw source document, parsed rows and a connection to
an isolated analytics staging database. This module never opens connections,
fetches provider data, or modifies the production payment ledger.
"""
import hashlib
import json
from decimal import Decimal


class FinancialImportConflictError(ValueError):
    """Raised when a previously imported document or entry changes identity/content."""


_CONFLICTS = (
    "financial import document content conflicts with stored evidence",
    "financial import entry conflicts with stored evidence",
    "financial import document content already imported under another reference",
    'duplicate key value violates unique constraint "financial_import_documents_source_kind_content_sha256_key"',
)


def _json_default(value):
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Unsupported financial import value: {type(value).__name__}")


def persist_financial_import(conn, *, source_kind, source_document, raw_content, entries,
                             authentication=None):
    """Persist each normalized entry idempotently; caller owns transaction.

    Re-importing identical bytes and rows is safe. Reusing a document name with
    changed bytes, or an entry ID with changed normalized content, is rejected.
    """
    if conn is None or not callable(getattr(conn, "execute", None)):
        raise ValueError("A staging database connection is required")
    if source_kind not in ("provider_cost", "payment_fee"):
        raise ValueError("Unsupported financial import source_kind")
    if not isinstance(source_document, str) or not source_document.strip():
        raise ValueError("source_document is required")
    if not isinstance(raw_content, (str, bytes)) or not raw_content:
        raise ValueError("Raw source document content is required")
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Parsed financial entries must be a list or tuple")

    raw_bytes = raw_content.encode("utf-8") if isinstance(raw_content, str) else raw_content
    digest = hashlib.sha256(raw_bytes).hexdigest()
    id_field = "entry_id" if source_kind == "provider_cost" else "fee_id"
    prepared = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each parsed financial entry must be an object")
        entry_id = entry.get(id_field)
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError(f"Each entry requires {id_field}")
        entry_id = entry_id.strip()
        if entry_id in seen:
            raise ValueError(f"Duplicate {id_field} in financial import")
        seen.add(entry_id)
        if entry.get("source_document") != source_document:
            raise ValueError("Entry source_document does not match imported document")
        stored_entry = dict(entry)
        if authentication is not None:
            stored_entry["_nabex_source_authentication"] = authentication
        prepared.append((entry_id, json.dumps(
            stored_entry, sort_keys=True, separators=(",", ":"), default=_json_default
        )))

    if authentication is not None:
        if not isinstance(authentication, dict) or not authentication:
            raise ValueError("Financial import authentication metadata must be a non-empty object")
        try:
            json.dumps(authentication, sort_keys=True, separators=(",", ":"), default=_json_default)
        except (TypeError, ValueError):
            raise ValueError("Financial import authentication metadata must be JSON serializable") from None

    inserted = 0
    replayed = 0
    for entry_id, payload in prepared:
        try:
            row = conn.execute(
                """
                SELECT nabex_analytics.persist_financial_import_entry(
                    %s, %s, %s, %s, %s::jsonb
                )
                """,
                (source_kind, source_document.strip(), digest, entry_id, payload),
            ).fetchone()
        except Exception as exc:
            if any(message in str(exc) for message in _CONFLICTS):
                raise FinancialImportConflictError(str(exc)) from exc
            raise
        if not row or not isinstance(row[0], bool):
            raise RuntimeError("Financial import persistence returned an invalid result")
        if row[0]:
            inserted += 1
        else:
            replayed += 1

    return {
        "source_kind": source_kind,
        "source_document": source_document.strip(),
        "content_sha256": digest,
        "entry_count": len(prepared),
        "inserted_count": inserted,
        "replayed_count": replayed,
    }
