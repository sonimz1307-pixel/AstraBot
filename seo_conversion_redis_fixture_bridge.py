"""Synthetic-only bridge from disposable Redis to offline cohort calculation.

Explicit bounded fixture subjects; never scans Redis or reads live accounts.
A current touch snapshot is not a historical snapshot or a complete event log.
"""
from datetime import datetime, timezone

from seo_conversion_identity_offline import Subject, SubjectVisit, calculate_linked
from seo_conversion_offline import _utc

MAX_SUBJECTS = 128


async def report_from_fixture_touches(
    store, subjects, registrations, payments, proofs, *, observed_from, as_of,
    refunds=None, expenses=None,
):
    if not isinstance(subjects, (list, tuple)) or len(subjects) > MAX_SUBJECTS:
        raise ValueError("bounded fixture subject list required")
    start, end = _utc(observed_from), _utc(as_of)
    if start >= end:
        raise ValueError("empty observation period")
    # Validate all synthetic subjects before any reads. Do not expose keys.
    for subject in subjects:
        store._key(subject)
    unique = tuple(dict.fromkeys(subjects))
    visits = []
    missing = 0
    outside = 0
    for subject in unique:
        # Redis read failure propagates: no falsely complete report.
        touch = await store.read(subject)
        if touch is None:
            missing += 1
            continue
        at = datetime.fromtimestamp(touch.at, timezone.utc)
        if not start <= at < end:
            outside += 1
            continue
        # Preserve ties instead of arbitrarily selecting a winning source.
        visits.extend(SubjectVisit(Subject("telegram", subject), s, at)
                      for s in touch.sources)
    result = calculate_linked(
        visits, registrations, payments, proofs, observed_from=start,
        as_of=end, refunds=refunds, expenses=expenses,
    )
    result["touch_snapshot"] = {
        "requested_fixture_subjects": len(unique),
        "missing_or_expired": missing,
        "outside_report_period": outside,
        "coverage_verified": False,
        "historical_snapshot": False,
        "atomic_cross_subject_snapshot": False,
    }
    return result
