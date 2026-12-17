"""Offline cohort calculation for issue #47.

Pure computation only. No DB, Redis, HTTP, hooks or real identifiers.
Inputs must be prevalidated, canonicalized pseudonymous fixture records.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from telegram_seo_attribution import SEO_SOURCES

WINDOW = timedelta(days=30)


@dataclass(frozen=True)
class Visit:
    customer: Optional[str]
    source: str
    at: datetime


@dataclass(frozen=True)
class Registration:
    customer: str
    at: datetime  # authoritative first registration, not first observed start


@dataclass(frozen=True)
class Payment:
    provider: str
    order: str
    customer: Optional[str]
    at: datetime  # confirmed/applied timestamp, not creation timestamp
    kopecks: int
    state: str


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(timezone.utc)


def _identity(value, optional=False):
    if optional and value is None:
        return
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ValueError("invalid opaque identifier")


def _row():
    return dict(observed_users=0, verified_new_registrations=0, known_existing_users=0,
                registration_unknown=0, registration_after_window=0, buyers=0, confirmed_orders=0,
                gross_confirmed_kopecks=0)


def calculate(visits, registrations, payments, *, observed_from, as_of):
    """First observed tagged touch within supplied history; 30-day outcome window.

    Ties across different sources are unattributed. Input identities must already
    have been resolved; unresolved payments are not guessed. All rows describe
    observed cohorts, not lifetime acquisitions or search-engine organic traffic.
    """
    start, end = _utc(observed_from), _utc(as_of)
    if start >= end:
        raise ValueError("empty observation period")
    first = {}
    unknown_visits = 0
    for v in visits:
        _identity(v.customer, optional=True)
        if v.source not in SEO_SOURCES:
            raise ValueError("invalid source")
        at = _utc(v.at)
        if not start <= at < end:
            continue
        if v.customer is None:
            unknown_visits += 1
            continue
        old = first.get(v.customer)
        if old is None or at < old[0]:
            first[v.customer] = (at, {v.source})
        elif at == old[0]:
            old[1].add(v.source)

    registered = {}
    for r in registrations:
        _identity(r.customer)
        at = _utc(r.at)
        if at >= end:
            continue
        if r.customer in registered and registered[r.customer] != at:
            raise ValueError("conflicting registration records")
        registered[r.customer] = at

    rows = {s: _row() for s in sorted(SEO_SOURCES)}
    attribution = {}
    tied = 0
    mature = 0
    for customer, (at, sources) in first.items():
        if len(sources) != 1:
            tied += 1
            continue
        source = next(iter(sources))
        attribution[customer] = (at, source)
        row = rows[source]
        row["observed_users"] += 1
        mature += int(at + WINDOW <= end)
        reg = registered.get(customer)
        if reg is None:
            row["registration_unknown"] += 1
        elif reg < at:
            row["known_existing_users"] += 1
        elif reg < at + WINDOW:
            row["verified_new_registrations"] += 1
        else:
            row["registration_after_window"] += 1

    orders = {}
    for p in payments:
        _identity(p.provider)
        _identity(p.order)
        _identity(p.customer, optional=True)
        at = _utc(p.at)
        if type(p.kopecks) is not int or p.kopecks <= 0:
            raise ValueError("positive integer kopecks required")
        if p.state not in {"applied", "pending", "canceled"}:
            raise ValueError("unsupported payment state")
        if p.state != "applied" or not start <= at < end:
            continue
        key = (p.provider, p.order)
        value = (p.customer, at, p.kopecks)
        if key in orders and orders[key] != value:
            raise ValueError("conflicting confirmed order records")
        orders[key] = value

    buyers = set()
    unassigned = {"confirmed_orders": 0, "gross_confirmed_kopecks": 0}
    for customer, at, amount in orders.values():
        touch = attribution.get(customer)
        if touch is None or not touch[0] <= at < touch[0] + WINDOW:
            unassigned["confirmed_orders"] += 1
            unassigned["gross_confirmed_kopecks"] += amount
            continue
        row = rows[touch[1]]
        row["confirmed_orders"] += 1
        row["gross_confirmed_kopecks"] += amount
        if customer not in buyers:
            buyers.add(customer)
            row["buyers"] += 1

    totals = {k: sum(row[k] for row in rows.values()) for k in _row()}
    return {"sources": rows, "totals": totals, "unattributed_payments": unassigned,
            "unresolved_visit_events": unknown_visits, "ambiguous_first_touch_users": tied,
            "mature_attributed_users": mature, "window_days": WINDOW.days,
            "observed_from": start.isoformat(), "as_of": end.isoformat(),
            "refunds_included": False, "profit_available": False,
            "mode": "offline_first_observed_tagged_touch"}
