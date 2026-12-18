"""Offline cohort calculation for issue #47.

Pure computation only. No DB, Redis, HTTP, hooks or real identifiers.
Inputs must be prevalidated, canonicalized pseudonymous fixture records.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from telegram_seo_attribution import SEO_SOURCES

WINDOW = timedelta(days=30)
COST_CATEGORIES = ("generation", "payment_fee", "partner_reward", "other_direct")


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


@dataclass(frozen=True)
class Refund:
    provider: str
    refund: str
    order: str
    at: datetime  # verified effective refund timestamp
    kopecks: int
    state: str


@dataclass(frozen=True)
class Expense:
    ledger: str
    event: str
    category: str
    at: datetime  # verified effective expense timestamp
    kopecks: int
    state: str
    customer: Optional[str] = None
    provider: Optional[str] = None
    order: Optional[str] = None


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


def calculate(visits, registrations, payments, *, observed_from, as_of, refunds=None, expenses=None):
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
    destinations = {}
    for order_key, (customer, at, amount) in orders.items():
        touch = attribution.get(customer)
        if touch is None or not touch[0] <= at < touch[0] + WINDOW:
            destinations[order_key] = unassigned
            unassigned["confirmed_orders"] += 1
            unassigned["gross_confirmed_kopecks"] += amount
            continue
        row = rows[touch[1]]
        destinations[order_key] = row
        row["confirmed_orders"] += 1
        row["gross_confirmed_kopecks"] += amount
        if customer not in buyers:
            buyers.add(customer)
            row["buyers"] += 1

    unmatched = None
    if refunds is not None:
        unmatched = _apply_refunds(refunds, orders, destinations, rows, unassigned, start, end)

    unmatched_expenses = None
    if expenses is not None:
        unmatched_expenses = _apply_expenses(
            expenses, orders, destinations, attribution, rows, unassigned, start, end
        )

    totals = {k: sum(row[k] for row in rows.values()) for k in next(iter(rows.values()))}
    return {"sources": rows, "totals": totals, "unattributed_payments": unassigned,
            "unresolved_visit_events": unknown_visits, "ambiguous_first_touch_users": tied,
            "mature_attributed_users": mature, "window_days": WINDOW.days,
            "observed_from": start.isoformat(), "as_of": end.isoformat(),
            "refunds_included": refunds is not None, "refund_coverage_verified": False,
            "unmatched_confirmed_refunds": unmatched,
            "expenses_included": expenses is not None, "expense_coverage_verified": False,
            "expense_reversals_included": False, "unmatched_confirmed_expenses": unmatched_expenses,
            "profit_available": False,
            "mode": "offline_first_observed_tagged_touch"}


def _apply_refunds(refunds, orders, destinations, rows, unassigned, start, end):
    """Match verified refunds to in-scope original purchases, not latest touch.

    Refunds after the 30-day acquisition window still reduce that purchase
    if observed by the report cutoff. Unknown/out-of-scope orders remain in
    a separate reconciliation bucket. An empty supplied iterable does not
    establish completeness of a real refund feed.
    """
    for row in [*rows.values(), unassigned]:
        row["confirmed_refunds"] = 0
        row["observed_refund_kopecks"] = 0
        row["net_after_observed_refunds_kopecks"] = row["gross_confirmed_kopecks"]
        row["fully_refunded_orders"] = 0

    unique = {}
    for refund in refunds:
        _identity(refund.provider)
        _identity(refund.refund)
        _identity(refund.order)
        at = _utc(refund.at)
        if type(refund.kopecks) is not int or refund.kopecks <= 0:
            raise ValueError("positive integer refund kopecks required")
        if refund.state not in {"confirmed", "pending", "canceled"}:
            raise ValueError("unsupported refund state")
        if refund.state != "confirmed" or not start <= at < end:
            continue
        key = (refund.provider, refund.refund)
        value = ((refund.provider, refund.order), at, refund.kopecks)
        if key in unique and unique[key] != value:
            raise ValueError("conflicting confirmed refund records")
        unique[key] = value

    unmatched = {"confirmed_refunds": 0, "observed_refund_kopecks": 0}
    refunded = {}
    for order_key, at, amount in unique.values():
        original = orders.get(order_key)
        if original is None:
            unmatched["confirmed_refunds"] += 1
            unmatched["observed_refund_kopecks"] += amount
            continue
        if at < original[1]:
            raise ValueError("refund precedes confirmed purchase")
        cumulative = refunded.get(order_key, 0) + amount
        if cumulative > original[2]:
            raise ValueError("refund exceeds confirmed purchase")
        refunded[order_key] = cumulative
        row = destinations[order_key]
        row["confirmed_refunds"] += 1
        row["observed_refund_kopecks"] += amount
        row["net_after_observed_refunds_kopecks"] -= amount

    for order_key, amount in refunded.items():
        if amount == orders[order_key][2]:
            destinations[order_key]["fully_refunded_orders"] += 1
    return unmatched


def _expense_row():
    return {**{f"observed_{category}_kopecks": 0 for category in COST_CATEGORIES},
            "confirmed_expenses": 0, "observed_expenses_kopecks": 0}


def _apply_expenses(expenses, orders, destinations, attribution, rows, unassigned, start, end):
    """Allocate observed direct expenses; not accounting profit.

    Payment fees and partner rewards follow the original verified order even
    when recognized later. Generation and other direct costs follow the
    customer's observed cohort window, including non-buyers. Unresolved or
    out-of-window costs stay separate. Positive expenses only; reversal,
    completeness, overhead, tax and accrual accounting are not established.
    """
    for row in [*rows.values(), unassigned]:
        row.update(_expense_row())
    unmatched = _expense_row()
    unique = {}
    for e in expenses:
        _identity(e.ledger)
        _identity(e.event)
        _identity(e.customer, optional=True)
        at = _utc(e.at)
        if e.category not in COST_CATEGORIES:
            raise ValueError("unsupported expense category")
        if type(e.kopecks) is not int or e.kopecks <= 0:
            raise ValueError("positive integer expense kopecks required")
        if e.state not in {"confirmed", "pending", "canceled"}:
            raise ValueError("unsupported expense state")
        order_bound = e.category in {"payment_fee", "partner_reward"}
        if order_bound:
            _identity(e.provider)
            _identity(e.order)
            if e.customer is not None:
                raise ValueError("order-bound expense must not specify customer")
        elif e.provider is not None or e.order is not None:
            raise ValueError("customer-bound expense must not specify order")
        if e.state != "confirmed" or not start <= at < end:
            continue
        key = (e.ledger, e.event)
        value = (e.category, at, e.kopecks, e.customer, e.provider, e.order)
        if key in unique and unique[key] != value:
            raise ValueError("conflicting confirmed expense records")
        unique[key] = value

    for category, at, amount, customer, provider, order in unique.values():
        if category in {"payment_fee", "partner_reward"}:
            order_key = (provider, order)
            original = orders.get(order_key)
            if original is not None and at < original[1]:
                raise ValueError("expense precedes confirmed purchase")
            row = destinations.get(order_key, unmatched)
        else:
            touch = attribution.get(customer)
            row = rows[touch[1]] if touch is not None and touch[0] <= at < touch[0] + WINDOW else unmatched
        row["confirmed_expenses"] += 1
        row[f"observed_{category}_kopecks"] += amount
        row["observed_expenses_kopecks"] += amount

    for row in [*rows.values(), unassigned]:
        if "net_after_observed_refunds_kopecks" in row:
            row["provisional_cash_contribution_kopecks"] = (
                row["net_after_observed_refunds_kopecks"] - row["observed_expenses_kopecks"]
            )
    return unmatched
