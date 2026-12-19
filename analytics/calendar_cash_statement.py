"""Calendar cash reporting from verified settlement evidence."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from analytics.financial_statement import statement

_MOSCOW = ZoneInfo("Europe/Moscow")
CASH_CATEGORIES = ("receipts", "cash_refunds", "payment_fees", "provider_costs", "operating_expenses", "taxes")


def calendar_cash_statement(*, start, end, sources):
    """Compute an end-exclusive Moscow calendar cash statement.

    Each category requires a complete, independently verified settlement
    export. Its control_entry_count and control_total_rub must come from the
    source export/manifest, not be inferred from the rows passed here. The
    supplied rows must match both controls before any amount is reported.
    A missing or partially covered category stays unavailable.
    """
    start_date, end_date = _period(start, end)
    if not isinstance(sources, dict) or set(sources).difference(CASH_CATEGORIES):
        raise ValueError("Settlement sources must be keyed by cash statement category")

    amounts = dict.fromkeys(CASH_CATEGORIES)
    coverage = {}
    seen = set()
    for category in CASH_CATEGORIES:
        source = sources.get(category)
        if source is None:
            continue
        if not isinstance(source, dict) or not _canonical_ref(source.get("source_ref")):
            raise ValueError("Settlement coverage requires an independent source reference")
        source_ref = source["source_ref"]
        covered_start, covered_end = _period(source.get("coverage_start"), source.get("coverage_end"))
        total, row_count = _period_total(
            source.get("entries"), start_date, end_date, covered_start, covered_end, seen,
        )
        control_count = source.get("control_entry_count")
        if type(control_count) is not int or control_count < 0:
            raise ValueError("Settlement source requires an independently verified integer control_entry_count")
        control_total = _nonnegative_rub(source.get("control_total_rub"))
        if row_count != control_count or total["export_total"] != control_total:
            raise ValueError("Settlement rows do not match the independent source control count and RUB total")
        period_covered = covered_start <= start_date and end_date <= covered_end
        # The source_ref and control totals are caller-provided assertions.
        # They prove internal consistency only, not signer identity or source
        # enumeration. Preserve the calculated values for diagnostics, while
        # explicitly refusing to label this category authenticated/complete.
        coverage[category] = dict(
            start=covered_start.isoformat(), end=covered_end.isoformat(),
            source_ref=source_ref, complete=False,
            period_covered_by_declared_window=period_covered,
            controls_match=True, source_authenticity_verified=False,
            source_coverage_verified=False,
            verification_status="unsigned_control_totals_only",
            entry_count=row_count, control_entry_count=control_count,
        )
        if period_covered:
            amounts[category] = total["period_total"]

    result = statement(**amounts)
    # source_ref and caller-provided control totals are identifiers/claims,
    # not cryptographic proof of origin. Keep component totals visible, but
    # fail closed until signed source manifests are verified at this boundary.
    result["cash_surplus_after_tax"] = None
    result["cash_margin_pct"] = None
    return dict(**result, start=start_date.isoformat(), end=end_date.isoformat(),
                timezone=_MOSCOW.key, coverage=coverage, profit_verification_status="not_authenticated")


def _period(start, end):
    start_date, end_date = _calendar_date(start), _calendar_date(end)
    if start_date >= end_date:
        raise ValueError("Cash statement requires an increasing YYYY-MM-DD date range")
    return start_date, end_date


def _calendar_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Cash statement dates must be ISO calendar dates") from None
    if parsed.isoformat() != value:
        raise ValueError("Cash statement dates must use YYYY-MM-DD")
    return parsed


def _period_total(entries, start, end, covered_start, covered_end, seen):
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Settlement entries must be a list or tuple")
    period_total = Decimal("0.00")
    export_total = Decimal("0.00")
    for entry in entries:
        if not isinstance(entry, dict) or not _canonical_ref(entry.get("event_id")):
            raise ValueError("A settlement entry requires a stable event ID")
        event_id = entry["event_id"]
        if event_id in seen:
            raise ValueError("Duplicate settlement event across cash statement sources")
        seen.add(event_id)
        posted_day = _moscow_posted_day(entry)
        if not covered_start <= posted_day < covered_end:
            raise ValueError("Settlement event falls outside its declared source coverage")
        amount = _nonnegative_rub(entry.get("amount_rub"))
        export_total += amount
        if start <= posted_day < end:
            period_total += amount
    return {"period_total": period_total, "export_total": export_total}, len(entries)


def _moscow_posted_day(entry):
    if "posted_date_msk" in entry:
        if "posted_at" in entry:
            raise ValueError("Provide one settlement posting date or timestamp")
        return _calendar_date(entry["posted_date_msk"])
    value = entry.get("posted_at")
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Settlement requires a valid posting timestamp") from None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Settlement requires a timezone-aware posting timestamp")
    return value.astimezone(_MOSCOW).date()


def _nonnegative_rub(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Settlement requires a finite nonnegative RUB amount") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("Settlement requires a finite nonnegative RUB amount")
    return amount


def _canonical_ref(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()
