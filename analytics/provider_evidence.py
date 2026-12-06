"""Strict normalization contract for persisted provider-generation evidence.

This module deliberately performs no provider API calls and no persistence.
Adapters may call it only after reading an authoritative provider task record
and the original queued job/billing metadata from a durable source.
"""

_REQUIRED_FIELDS = (
    "provider", "model", "status", "provider_task_id",
    "job_id", "charge_ref_id", "charge_reason",
)


def build_generation_evidence(record):
    """Return the exact reconciliation shape without conflating identifiers.

    provider_task_id becomes generation_ref (the provider invoice join key).
    job_id remains the platform's internal queue/job identifier.
    charge_ref_id and charge_reason must come from the original billing event.
    """
    if not isinstance(record, dict):
        raise ValueError("Provider generation evidence must be a mapping")

    values = {}
    for field in _REQUIRED_FIELDS:
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Provider generation evidence requires {field}")
        values[field] = value.strip()

    provider = values["provider"].lower()
    status = values["status"].lower()
    if not provider or not status:
        raise ValueError("Provider and status must be non-empty")

    return {
        "generation_ref": values["provider_task_id"],
        "provider_task_id": values["provider_task_id"],
        "internal_job_id": values["job_id"],
        "provider": provider,
        "model": values["model"],
        "status": status,
        "charge_ref": values["charge_ref_id"],
        "charge_reason": values["charge_reason"],
    }
