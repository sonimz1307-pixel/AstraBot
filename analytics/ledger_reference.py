"""Resolve caller charge references against an actual persisted billing-ledger row.

This module is pure: it performs no database access and never guesses a UUID.
The caller must supply a ledger row fetched from the authoritative ledger.
"""


def resolve_persisted_ledger_reference(source_ref, ledger_row):
    """Return the persisted UUID ref_id only when source_ref matches the row.

    A source reference can match either the persisted ref_id or the original
    caller value retained in meta.ref_tag by billing_db.add_tokens.
    """
    if not isinstance(source_ref, str) or not source_ref.strip():
        raise ValueError("source_ref is required")
    if not isinstance(ledger_row, dict):
        raise ValueError("ledger_row must be a mapping")

    persisted_ref = ledger_row.get("ref_id")
    if not isinstance(persisted_ref, str) or not persisted_ref.strip():
        raise ValueError("ledger row requires persisted ref_id")

    source_ref = source_ref.strip()
    persisted_ref = persisted_ref.strip()
    if source_ref == persisted_ref:
        return persisted_ref

    meta = ledger_row.get("meta")
    if isinstance(meta, dict):
        ref_tag = meta.get("ref_tag")
        if isinstance(ref_tag, str) and ref_tag.strip() == source_ref:
            return persisted_ref

    raise ValueError("source_ref does not match persisted ledger ref_id or meta.ref_tag")
