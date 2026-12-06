"""Append-only persistence boundary for provider-generation evidence.

This module never opens a database connection. Callers must provide a
connection to the isolated analytics staging database using a dedicated
ingestion role. It is not wired into AstraBot workers or production billing.
"""
from analytics.provider_evidence import build_generation_evidence

_ALLOWED_STATUSES = frozenset({
    "submitted", "queued", "running", "success", "failed", "cancelled", "unknown",
})


class EvidenceConflictError(ValueError):
    """Raised when an immutable task or charge identity is reused inconsistently."""


def persist_generation_evidence(
    conn, provider_task, submission, *, observed_at, source
):
    """Persist one immutable task/charge mapping and an idempotent status event.

    The caller owns the transaction. Replaying identical evidence is safe;
    reusing a provider task ID or charge identity with different metadata fails.
    """
    if conn is None or not callable(getattr(conn, "execute", None)):
        raise ValueError("A database connection is required")
    if observed_at is None:
        raise ValueError("observed_at is required")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source is required")

    evidence = build_generation_evidence(provider_task, submission)
    status = evidence["status"]
    if status not in _ALLOWED_STATUSES:
        raise ValueError("Unsupported provider task status")

    values = (
        evidence["provider"], evidence["model"], evidence["provider_task_id"],
        evidence["internal_job_id"], evidence["charge_ref"],
        evidence["charge_reason"], observed_at,
    )
    inserted = conn.execute(
        """
        INSERT INTO nabex_analytics.provider_generation_evidence
            (provider, model, provider_task_id, internal_job_id,
             charge_ref, charge_reason, source_recorded_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING evidence_id
        """,
        values,
    ).fetchone()

    if inserted is None:
        existing = conn.execute(
            """
            SELECT provider, model, provider_task_id, internal_job_id,
                   charge_ref, charge_reason
              FROM nabex_analytics.provider_generation_evidence
             WHERE (provider = %s AND provider_task_id = %s)
                OR (charge_ref = %s AND charge_reason = %s)
            """,
            (
                evidence["provider"], evidence["provider_task_id"],
                evidence["charge_ref"], evidence["charge_reason"],
            ),
        ).fetchall()
        expected = values[:6]
        if not existing or any(tuple(row) != expected for row in existing):
            raise EvidenceConflictError(
                "Provider task or token charge identity conflicts with stored evidence"
            )

    conn.execute(
        """
        INSERT INTO nabex_analytics.provider_generation_status_events
            (provider, provider_task_id, status, observed_at, source)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (
            evidence["provider"], evidence["provider_task_id"],
            status, observed_at, source.strip(),
        ),
    )
    return {"evidence": evidence, "status": status, "inserted": inserted is not None}
