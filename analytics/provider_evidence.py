"""Strict normalization contract for persisted provider-generation evidence.

No provider API calls or persistence occur here. Provider task evidence and
AstraBot's original submission/billing evidence are supplied independently.
"""

_PROVIDER_FIELDS = ("provider", "model", "status", "provider_task_id")
_SUBMISSION_FIELDS = ("provider", "model", "job_id", "charge_ref_id", "charge_reason")


def _required(record, field, source):
    if not isinstance(record, dict):
        raise ValueError(f"{source} evidence must be a mapping")
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source} evidence requires {field}")
    return value.strip()


def build_generation_evidence(provider_task, submission):
    """Join independently persisted task and charge metadata without guessing.

    The provider's task ID becomes generation_ref. AstraBot's job_id and
    token-ledger charge_ref_id remain separate. Provider/model disagreement
    between the task record and the original submission is rejected.
    """
    task = {field: _required(provider_task, field, "Provider task")
            for field in _PROVIDER_FIELDS}
    source = {field: _required(submission, field, "Submission")
              for field in _SUBMISSION_FIELDS}

    provider = task["provider"].lower()
    submission_provider = source["provider"].lower()
    model = task["model"]
    submission_model = source["model"]
    if provider != submission_provider:
        raise ValueError("Provider task and submission provider mismatch")
    if model.casefold() != submission_model.casefold():
        raise ValueError("Provider task and submission model mismatch")

    return {
        "generation_ref": task["provider_task_id"],
        "provider_task_id": task["provider_task_id"],
        "internal_job_id": source["job_id"],
        "provider": provider,
        "model": model,
        "status": task["status"].lower(),
        "charge_ref": source["charge_ref_id"],
        "charge_reason": source["charge_reason"],
    }
