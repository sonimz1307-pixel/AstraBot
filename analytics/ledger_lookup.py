"""Narrow, read-only lookup of authoritative token-ledger charge evidence.

This is an ingestion/reconciliation boundary, not an MCP tool. Callers must
supply a dedicated connection whose database role can read only the required
ledger columns. No connection is opened here and no billing data is mutated.
"""
from analytics.ledger_reference import resolve_persisted_ledger_reference


def fetch_persisted_ledger_evidence(connection, source_ref, expected_reason, *, expected_user_id=None):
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
    if expected_user_id is not None and (
        isinstance(expected_user_id, bool)
        or not isinstance(expected_user_id, int)
        or expected_user_id <= 0
    ):
        raise ValueError("expected_user_id must be a positive integer")

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            if expected_user_id is None:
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
            else:
                cursor.execute(
                    """
                    SELECT ref_id, reason, delta_tokens, meta, created_at, telegram_user_id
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

    if expected_user_id is None:
        ref_id, reason, delta_tokens, meta, created_at = rows[0]
        ledger_user_id = None
    else:
        ref_id, reason, delta_tokens, meta, created_at, ledger_user_id = rows[0]
        if ledger_user_id != expected_user_id:
            raise ValueError("Ledger owner does not match expected billing user")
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
    result = {
        "ref_id": persisted_ref,
        "reason": reason,
        "delta_tokens": delta_tokens,
        "meta": meta,
        "created_at": created_at,
    }
    if expected_user_id is not None:
        result["telegram_user_id"] = ledger_user_id
    return result
