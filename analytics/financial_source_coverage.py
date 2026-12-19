"""Validate imported financial rows against an independently sourced period manifest.

This is a completeness check, not proof that a manifest is authentic. The caller
must obtain document names, control counts and per-currency totals from an
authoritative provider/processor export manifest or independently verified
statement. Rows outside the half-open reporting period are rejected.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


_FIELDS = {
    "provider_cost": ("entry_id", "incurred_at"),
    "payment_fee": ("fee_id", "charged_at"),
    "tbank_settlement": ("payment_id", "transfer_date"),
}


def verify_financial_source_coverage(entries, *, source_kind, period_start,
                                     period_end, documents):
    """Compare normalized rows to independent per-document count and amount controls.

    documents is a sequence of mappings with source_document,
    control_entry_count, control_totals_by_currency, manifest_source and
    manifest_reference. Totals are checked in original currencies before FX.
    The reporting interval is [period_start, period_end), using calendar dates.
    """
    if source_kind not in _FIELDS:
        raise ValueError("Unsupported financial source kind")
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Financial source entries must be a list or tuple")
    if not isinstance(documents, (list, tuple)) or not documents:
        raise ValueError("At least one independently controlled source document is required")
    start = _as_date(period_start, "period_start")
    end = _as_date(period_end, "period_end")
    if start >= end:
        raise ValueError("Reporting period start must precede end")

    id_field, time_field = _FIELDS[source_kind]
    controls = {}
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError("Each source document control must be a mapping")
        name = document.get("source_document")
        source = document.get("manifest_source")
        reference = document.get("manifest_reference")
        count = document.get("control_entry_count")
        totals = document.get("control_totals_by_currency")
        if not isinstance(name, str) or not name or name != name.strip():
            raise ValueError("Source document control requires a canonical document name")
        if name in controls:
            raise ValueError("Duplicate source document in coverage manifest")
        if not isinstance(source, str) or not source.strip() or not isinstance(reference, str) or not reference.strip():
            raise ValueError("Independent manifest provenance is required for every document")
        if type(count) is not int or count < 0:
            raise ValueError("Document control_entry_count must be a nonnegative integer")
        if not isinstance(totals, dict):
            raise ValueError("Document control totals by currency are required")
        normalized_totals = {}
        for currency, amount in totals.items():
            if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or currency != currency.upper():
                raise ValueError("Control totals require uppercase ISO currency codes")
            normalized_totals[currency] = _money(amount)
        if count == 0 and normalized_totals:
            raise ValueError("A zero-entry document must have zero control totals")
        if count > 0 and not normalized_totals:
            raise ValueError("Nonempty documents require per-currency control totals")
        controls[name] = {
            "count": count,
            "totals": normalized_totals,
            "manifest_source": source.strip(),
            "manifest_reference": reference.strip(),
        }

    observed = {name: {"count": 0, "totals": {}} for name in controls}
    seen_ids = set()
    issues = []
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("Each financial source entry must be a mapping")
        entry_id = row.get(id_field)
        document = row.get("source_document")
        currency = row.get("currency")
        if not isinstance(entry_id, str) or not entry_id.strip() or entry_id != entry_id.strip():
            raise ValueError(f"Each financial source entry requires a canonical {id_field}")
        if entry_id in seen_ids:
            raise ValueError(f"Duplicate financial source {id_field}")
        seen_ids.add(entry_id)
        if document not in controls:
            issues.append({"entry_id": entry_id, "reason": "document_not_in_manifest"})
            continue
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or currency != currency.upper():
            raise ValueError("Financial source entry requires an uppercase ISO currency code")
        amount = _money(row.get("amount"))
        occurred = _as_occurrence_date(row.get(time_field), time_field)
        if not start <= occurred < end:
            issues.append({"entry_id": entry_id, "reason": "outside_reporting_period"})
            continue
        bucket = observed[document]
        bucket["count"] += 1
        bucket["totals"][currency] = bucket["totals"].get(currency, Decimal("0")) + amount

    document_results = []
    for name, control in controls.items():
        actual = observed[name]
        mismatches = []
        if actual["count"] != control["count"]:
            mismatches.append("entry_count_mismatch")
        currencies = set(actual["totals"]) | set(control["totals"])
        for currency in sorted(currencies):
            if actual["totals"].get(currency, Decimal("0")) != control["totals"].get(currency, Decimal("0")):
                mismatches.append("amount_mismatch:" + currency)
        document_results.append({
            "source_document": name,
            "expected_entry_count": control["count"],
            "observed_entry_count": actual["count"],
            "expected_totals_by_currency": control["totals"],
            "observed_totals_by_currency": actual["totals"],
            "manifest_source": control["manifest_source"],
            "manifest_reference": control["manifest_reference"],
            "issues": mismatches,
            "is_complete": not mismatches,
        })
        for issue in mismatches:
            issues.append({"source_document": name, "reason": issue})

    complete = not issues and all(item["is_complete"] for item in document_results)
    return {
        "source_kind": source_kind,
        "period_start": start,
        "period_end_exclusive": end,
        "document_count": len(document_results),
        "entry_count": sum(item["observed_entry_count"] for item in document_results),
        "is_complete": complete,
        "issues": issues,
        "documents": document_results,
        "totals_by_currency": _sum_totals(observed),
        "completeness_note": (
            "Controls matched. Completeness still depends on the authenticity and scope "
            "of the independently supplied source manifest."
        ),
    }


def _as_date(value, field):
    # datetime subclasses date; reject it explicitly so callers cannot
    # silently shift a timestamp into a calendar-day reporting boundary.
    if isinstance(value, datetime):
        raise ValueError(f"{field} must be a valid ISO calendar date")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            # Coverage boundaries and manifest dates are calendar dates, not
            # timestamps. Reject suffixes instead of silently truncating them.
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError(f"{field} must be a valid ISO calendar date")


def _money(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Financial control amount must be numeric") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("Financial control amount must be finite and nonnegative")
    return amount


def _sum_totals(observed):
    totals = {}
    for document in observed.values():
        for currency, amount in document["totals"].items():
            totals[currency] = totals.get(currency, Decimal("0")) + amount
    return totals


def _as_occurrence_date(value, field):
    """Accept an ISO calendar date or ISO timestamp for source-row events.

    Period boundaries intentionally use _as_date and remain calendar-date
    only. Source records, however, legitimately carry timestamps such as
    charged_at and incurred_at; parse them strictly without truncating
    arbitrary suffixes.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            # PostgreSQL may materialize an ISO calendar date stored in a
            # timestamp-without-time-zone column as midnight. Preserve that
            # date-only meaning; reject actual wall-clock timestamps without TZ.
            if value.time().isoformat() == "00:00:00":
                return value.date()
            raise ValueError(f"{field} timestamp must include a timezone")
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            try:
                normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
                timestamp = datetime.fromisoformat(normalized)
                if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                    raise ValueError
                return timestamp.date()
            except ValueError:
                pass
    raise ValueError(f"{field} must be a valid ISO date or timestamp; timestamps require a timezone")
