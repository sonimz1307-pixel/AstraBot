"""Calendar cash reporting from verified settlement evidence."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from analytics.financial_statement import statement

_MOSCOW = ZoneInfo("Europe/Moscow")
CASH_CATEGORIES = ("receipts", "cash_refunds", "payment_fees", "provider_costs", "operating_expenses", "taxes")


def calendar_cash_statement(*, start, end, sources):
    """Compute an end-exclusive Moscow calendar cash statement.

    For each category, the caller provides a complete, independently verified
    settlement export with coverage_start, coverage_end, source_ref and entries.
    An entry contains a namespaced event_id and amount_rub, with a timezone-aware
    posted_at or an explicitly verified posted_date_msk. A missing or partially
    covered category stays unavailable.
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
        covered_start, covered_end = _period(source.get("coverage_start"), source.get("coverage_end"))
        total = _period_total(source.get("entries"), start_date, end_date, covered_start, covered_end, seen)
        complete = covered_start <= start_date and end_date <= covered_end
        coverage[category] = dict(start=covered_start.isoformat(), end=covered_end.isoformat(),
                                  source_ref=source["source_ref"], complete=complete)
        if complete:
            amounts[category] = total

    return dict(**statement(**amounts), start=start_date.isoformat(), end=end_date.isoformat(),
                timezone=_MOSCOW.key, coverage=coverage)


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
    total = Decimal("0.00")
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
        if start <= posted_day < end:
            total += amount
    return total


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
