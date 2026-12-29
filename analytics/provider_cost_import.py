"""Read-only importer for normalized provider cost CSV exports.

This module does not call provider APIs or write to a database. It accepts
invoice/usage-export rows after a human or upstream export step and preserves
the source document and generation reference for auditability.
"""
import csv
import io
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation

from analytics.fx import convert_to_rub

REQUIRED_COLUMNS = (
    "entry_id", "provider", "model", "generation_ref", "amount", "currency",
    "incurred_at", "source_document",
)
OPTIONAL_FX_COLUMNS = ("rate_to_rub", "rate_date", "rate_source")


def _required(row, field):
    value = row.get(field) or ""
    if not value.strip():
        raise ValueError(f"Missing required provider cost field: {field}")
    return value.strip()


def _required_identifier(row, field):
    value = _required(row, field)
    if row.get(field) != value:
        raise ValueError(f"Provider cost {field} must be a canonical identifier")
    return value


def _amount(value):
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid provider cost amount") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("Provider cost amount must be finite and nonnegative")
    return amount


def parse_provider_cost_csv(content):
    """Parse normalized CSV; missing FX is retained as pending, never guessed.

    Required columns: entry_id, provider, model, generation_ref, amount,
    currency, incurred_at, source_document.
    Optional FX columns must be supplied together. Dates are ISO-8601.
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Provider cost CSV is empty")
    reader = csv.DictReader(io.StringIO(content))
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)):
        raise ValueError("Duplicate CSV column names")
    missing = [field for field in REQUIRED_COLUMNS if field not in headers]
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(missing))
    unexpected = [field for field in headers
                  if field not in REQUIRED_COLUMNS and field not in OPTIONAL_FX_COLUMNS]
    if unexpected:
        raise ValueError("Unexpected provider cost CSV columns: " + ", ".join(unexpected))
    present_fx = [field for field in OPTIONAL_FX_COLUMNS if field in headers]
    if present_fx and len(present_fx) != len(OPTIONAL_FX_COLUMNS):
        raise ValueError("FX evidence columns must be supplied together")

    rows, seen = [], set()
    for line_number, row in enumerate(reader, start=2):
        if not row:
            continue
        if None in row:
            raise ValueError(f"Too many CSV fields at line {line_number}")
        if all(not (value or "").strip() for value in row.values()):
            continue
        entry_id = _required_identifier(row, "entry_id")
        if entry_id in seen:
            raise ValueError(f"Duplicate provider cost entry_id at CSV line {line_number}")
        seen.add(entry_id)
        provider = _required(row, "provider").lower()
        model = _required(row, "model")
        generation_ref = _required_identifier(row, "generation_ref")
        amount = _amount(_required(row, "amount"))
        currency = _required(row, "currency").upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError(f"Invalid currency at CSV line {line_number}")
        incurred_text = _required(row, "incurred_at")
        try:
            # Preserve calendar dates as dates. datetime.fromisoformat also
            # accepts YYYY-MM-DD and turns it into a naive midnight datetime,
            # which loses the distinction needed by downstream coverage checks.
            incurred_at = date.fromisoformat(incurred_text)
        except ValueError:
            try:
                incurred_at = datetime.fromisoformat(incurred_text.replace("Z", "+00:00"))
                if incurred_at.tzinfo is None or incurred_at.utcoffset() is None:
                    raise ValueError
            except ValueError:
                raise ValueError(
                    f"Invalid incurred_at at CSV line {line_number}; timestamps require a timezone"
                ) from None
        source_document = _required_identifier(row, "source_document")

        record = {
            "entry_id": entry_id,
            "provider": provider,
            "model": model,
            "generation_ref": generation_ref,
            "amount": amount,
            "currency": currency,
            "incurred_at": incurred_at,
            "source_document": source_document,
            "fx_status": "pending",
            "amount_rub": None,
        }
        if present_fx:
            fx_values = {field: (row.get(field) or "").strip() for field in OPTIONAL_FX_COLUMNS}
            if all(fx_values.values()):
                try:
                    rate_date = date.fromisoformat(fx_values["rate_date"])
                except ValueError:
                    raise ValueError(f"Invalid rate_date at CSV line {line_number}") from None
                converted = convert_to_rub(
                    amount=amount,
                    currency=currency,
                    rate_to_rub=fx_values["rate_to_rub"],
                    rate_date=rate_date,
                    rate_source=fx_values["rate_source"],
                )
                record.update({
                    "rate_to_rub": converted["rate_to_rub"],
                    "rate_date": converted["rate_date"],
                    "rate_source": converted["rate_source"],
                    "amount_rub": converted["amount_rub"],
                    "fx_status": "converted",
                })
            elif any(fx_values.values()):
                raise ValueError(f"Incomplete FX evidence at CSV line {line_number}")
        rows.append(record)
    return rows


def reconcile_provider_costs(cost_entries, generation_entries, charge_entries):
    """Match provider invoice lines to successful jobs and token charge refs.

    All inputs are normalized, independently sourced records. No API calls or
    database writes occur here. A cost line is matched only when its generation
    exists, provider/model agree, the job is successful, and its stable charge
    reference points to a negative token-ledger entry. Missing source sets are
    reported as unavailable; they are never treated as empty/zero.
    """
    sources = {
        "cost_entries": cost_entries,
        "generation_entries": generation_entries,
        "charge_entries": charge_entries,
    }
    missing_sources = [name for name, value in sources.items() if value is None]
    for name, value in sources.items():
        if value is not None and not isinstance(value, (list, tuple)):
            raise ValueError(f"{name} must be a list or tuple")

    if missing_sources:
        return {
            "is_reconciled": False,
            "missing_sources": missing_sources,
            "cost_count": 0 if cost_entries is None else len(cost_entries),
            "matched_count": 0,
            "unmatched_entry_ids": [],
            "ambiguous_generation_refs": [],
            "issues": [],
            "total_rub": None,
            "by_model": [],
        }

    generations = {}
    generation_charge_refs = {}
    for job in generation_entries:
        if not isinstance(job, dict):
            raise ValueError("Each generation entry must be a mapping")
        generation_ref = job.get("generation_ref")
        if (not isinstance(generation_ref, str) or not generation_ref.strip()
                or generation_ref != generation_ref.strip()):
            raise ValueError("Each generation needs a canonical generation_ref")
        if generation_ref in generations:
            raise ValueError("Duplicate generation_ref in generation evidence")
        provider = job.get("provider")
        model = job.get("model")
        status = job.get("status")
        charge_ref = job.get("charge_ref")
        charge_reason = job.get("charge_reason")
        if not all(isinstance(value, str) and value.strip()
                   for value in (provider, model, status, charge_ref, charge_reason)):
            raise ValueError("Generation evidence requires provider, model, status, charge_ref and charge_reason")
        if charge_ref != charge_ref.strip():
            raise ValueError("Generation evidence requires a canonical charge_ref")
        normalized_charge_ref = charge_ref
        if normalized_charge_ref in generation_charge_refs:
            raise ValueError("A token charge reference is assigned to multiple provider generations")
        generation_charge_refs[normalized_charge_ref] = generation_ref
        generations[generation_ref] = {
            "provider": provider.strip().lower(),
            "model": model.strip().casefold(),
            "status": status.strip().lower(),
            "charge_ref": charge_ref.strip(),
            "charge_reason": charge_reason.strip(),
        }

    charges = {}
    for charge in charge_entries:
        if not isinstance(charge, dict):
            raise ValueError("Each charge entry must be a mapping")
        ref_id = charge.get("ref_id")
        reason = charge.get("reason")
        delta = charge.get("delta_tokens")
        if (not isinstance(ref_id, str) or not ref_id.strip()
                or ref_id != ref_id.strip()):
            raise ValueError("Each charge entry needs a canonical ref_id")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Each charge entry needs a reason")
        if isinstance(delta, bool):
            raise ValueError("Each charge entry needs an integer delta_tokens")
        try:
            delta = int(delta)
        except (ValueError, TypeError):
            raise ValueError("Each charge entry needs an integer delta_tokens") from None
        if str(delta) != str(charge.get("delta_tokens")).strip():
            raise ValueError("Each charge entry needs an integer delta_tokens")
        if ref_id in charges:
            raise ValueError("Duplicate charge ref_id in charge evidence")
        charges[ref_id] = {"reason": reason.strip(), "delta_tokens": delta}

    # Multiple invoice lines tied to one generation are ambiguous until
    # independently classified as separate billable components. Never sum them
    # automatically: doing so could double-count a duplicated provider charge.
    generation_line_counts = {}
    for cost in cost_entries:
        if isinstance(cost, dict):
            ref = cost.get("generation_ref")
            if isinstance(ref, str) and ref.strip():
                generation_line_counts[ref.strip()] = generation_line_counts.get(ref.strip(), 0) + 1
    ambiguous_generation_refs = {
        ref for ref, count in generation_line_counts.items() if count > 1
    }

    seen_cost_ids = set()
    unmatched, issues, matched = [], [], []
    by_model = {}
    total_rub = Decimal("0.00")
    has_unknown_fx = False

    for cost in cost_entries:
        if not isinstance(cost, dict):
            raise ValueError("Each provider cost entry must be a mapping")
        entry_id = cost.get("entry_id")
        generation_ref = cost.get("generation_ref")
        provider = cost.get("provider")
        model = cost.get("model")
        if not all(isinstance(value, str) and value.strip()
                   for value in (entry_id, generation_ref, provider, model)):
            raise ValueError("Provider cost entry requires ID, generation_ref, provider and model")
        if entry_id != entry_id.strip() or generation_ref != generation_ref.strip():
            raise ValueError("Provider cost entry requires canonical entry_id and generation_ref")
        if entry_id in seen_cost_ids:
            raise ValueError("Duplicate provider cost entry_id")
        seen_cost_ids.add(entry_id)

        job = generations.get(generation_ref)
        problem = None
        if job is None:
            problem = "generation_not_found"
        elif job["status"] not in {"success", "succeeded", "completed", "done"}:
            problem = "generation_not_successful"
        elif job["provider"] != provider.strip().lower():
            problem = "provider_mismatch"
        elif job["model"] != model.strip().casefold():
            problem = "model_mismatch"
        else:
            charge = charges.get(job["charge_ref"])
            if charge is None:
                problem = "charge_not_found"
            elif charge["delta_tokens"] >= 0:
                problem = "charge_is_not_a_debit"
            elif charge["reason"] != job["charge_reason"]:
                problem = "charge_reason_mismatch"

        if problem:
            unmatched.append(entry_id)
            issues.append({"entry_id": entry_id, "generation_ref": generation_ref,
                           "reason": problem})
            continue

        amount_rub = cost.get("amount_rub")
        if amount_rub is None:
            has_unknown_fx = True
        else:
            amount_rub = _amount(str(amount_rub))
            total_rub += amount_rub
        group = by_model.setdefault(model.strip(), {
            "model": model.strip(), "matched_count": 0,
            "unknown_fx_count": 0, "ambiguous_count": 0,
            "total_rub": Decimal("0.00"),
        })
        group["matched_count"] += 1
        if generation_ref in ambiguous_generation_refs:
            group["ambiguous_count"] += 1
            issues.append({
                "entry_id": entry_id,
                "generation_ref": generation_ref,
                "reason": "multiple_invoice_lines_for_generation",
            })
        if amount_rub is None:
            group["unknown_fx_count"] += 1
        else:
            group["total_rub"] += amount_rub
        matched.append(entry_id)

    has_ambiguous_lines = bool(ambiguous_generation_refs)
    return {
        "is_reconciled": not unmatched and not has_unknown_fx and not has_ambiguous_lines,
        "missing_sources": [],
        "cost_count": len(cost_entries),
        "matched_count": len(matched),
        "matched_entry_ids": matched,
        "unmatched_entry_ids": unmatched,
        "ambiguous_generation_refs": sorted(ambiguous_generation_refs),
        "issues": issues,
        "total_rub": None if unmatched or has_unknown_fx or has_ambiguous_lines else total_rub,
        "by_model": [
            {**row, "total_rub": None if row["unknown_fx_count"] or row["ambiguous_count"] else row["total_rub"]}
            for row in sorted(by_model.values(), key=lambda item: item["model"].casefold())
        ],
    }
