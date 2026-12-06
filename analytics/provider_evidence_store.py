"""Append-only persistence boundary for provider-generation evidence.

The caller supplies a connection to the isolated analytics staging database.
Persistence is delegated to a narrowly scoped SECURITY DEFINER function so the
ingestion role needs EXECUTE, not direct SELECT/INSERT privileges on evidence
tables. This module never opens a database connection.
"""
from analytics.provider_evidence import build_generation_evidence_from_ledger


class EvidenceConflictError(ValueError):
    """Raised when an immutable task or charge identity is reused inconsistently."""


_CONFLICT_MESSAGE = (
    "Provider task or token charge identity conflicts with stored evidence"
)


def persist_generation_evidence(
    conn, provider_task, submission, *, ledger_row, observed_at, source
):
    """Persist immutable task/charge mapping and status event atomically.

    The caller owns the transaction. The database function performs the
    idempotency check and both inserts under one transaction. Replays of
    identical evidence are safe; conflicting identity reuse is rejected.
    """
    if conn is None or not callable(getattr(conn, "execute", None)):
        raise ValueError("A database connection is required")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    if not isinstance(ledger_row, dict) or ledger_row.get("created_at") is None:
        raise ValueError("Verified ledger evidence requires its original created_at timestamp")

    evidence = build_generation_evidence_from_ledger(provider_task, submission, ledger_row)
    status = evidence["status"]
    allowed_statuses = {
        "submitted", "queued", "running", "success", "failed", "cancelled", "unknown",
    }
    if status not in allowed_statuses:
        raise ValueError("Unsupported provider task status")

    try:
        row = conn.execute(
            """
            SELECT nabex_analytics.persist_provider_generation_evidence(
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                evidence["provider"], evidence["model"],
                evidence["provider_task_id"], evidence["internal_job_id"],
                evidence["charge_ref"], evidence["charge_reason"], ledger_row["created_at"],
                status, observed_at, source.strip(),
            ),
        ).fetchone()
    except Exception as exc:
        if _CONFLICT_MESSAGE in str(exc):
            raise EvidenceConflictError(_CONFLICT_MESSAGE) from exc
        raise

    if not row or not isinstance(row[0], bool):
        raise RuntimeError("Evidence persistence function returned an invalid result")
    return {"evidence": evidence, "status": status, "inserted": row[0]}
