"""Narrow, read-only lookup of authoritative token-ledger charge evidence.

This is an ingestion/reconciliation boundary, not an MCP tool. Callers must
supply a dedicated connection whose database role can read only the required
ledger columns. No connection is opened here and no billing data is mutated.
"""
from analytics.ledger_reference import resolve_persisted_ledger_reference


def fetch_persisted_ledger_evidence(connection, source_ref, expected_reason):
    """Fetch one debit row by persisted UUID or original meta.ref_tag.

    The query projects only the required ledger identity, debit and timestamp fields.
    Ambiguous, missing, non-debit, or reason-mismatched records are rejected.
    """
    if connection is None or not callable(getattr(connection, "cursor", None)):
        raise ValueError("A ledger database connection is required")
    if not isinstance(source_ref, str) or not source_ref.strip():
        raise ValueError("source_ref is required")
    if not isinstance(expected_reason, str) or not expected_reason.strip():
        raise ValueError("expected_reason is required")

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT ref_id, reason, delta_tokens, meta, created_at
                  FROM public.bot_balance_ledger
                 WHERE ref_id::text = %s
                    OR meta->>'ref_tag' = %s
                 ORDER BY created_at DESC
                 LIMIT 2
                """,
                (source_ref.strip(), source_ref.strip()),
            )
            rows = cursor.fetchall()

    if len(rows) != 1:
        raise ValueError("Ledger reference is missing or ambiguous")

    ref_id, reason, delta_tokens, meta, created_at = rows[0]
    if not isinstance(reason, str) or reason.strip() != expected_reason.strip():
        raise ValueError("Ledger charge reason does not match submission")
    if isinstance(delta_tokens, bool) or not isinstance(delta_tokens, (int, float)):
        raise ValueError("Ledger token delta is invalid")
    if delta_tokens >= 0:
        raise ValueError("Ledger row is not a token debit")
    if not isinstance(meta, dict):
        raise ValueError("Ledger metadata is invalid")
    if created_at is None:
        raise ValueError("Ledger charge timestamp is missing")

    row = {"ref_id": str(ref_id), "reason": reason, "delta_tokens": delta_tokens, "meta": meta}
    persisted_ref = resolve_persisted_ledger_reference(source_ref, row)
    return {
        "ref_id": persisted_ref,
        "reason": reason,
        "delta_tokens": delta_tokens,
        "meta": meta,
        "created_at": created_at,
    }
