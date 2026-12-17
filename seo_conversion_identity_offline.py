"""Synthetic identity adapter for issue #47.

No storage or live identity lookup. Proofs must be supplied by a trusted
fixture producer. This module does not verify account ownership itself.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from seo_conversion_offline import Visit, Registration, Payment, Expense, calculate, _utc, _identity


@dataclass(frozen=True)
class Subject:
    namespace: str
    opaque_id: str


@dataclass(frozen=True)
class LinkProof:
    subject: Subject
    customer: str
    verified_at: datetime
    valid_from: datetime
    valid_until: Optional[datetime] = None


def _subject(subject):
    if not isinstance(subject, Subject) or subject.namespace not in {"telegram", "workspace"}:
        raise ValueError("invalid identity namespace")
    _identity(subject.opaque_id)


class FixtureIdentityIndex:
    """Resolve only explicit, time-valid links known by report cutoff."""

    def __init__(self, proofs, *, as_of):
        self.as_of = _utc(as_of)
        self._links = defaultdict(list)
        for p in proofs:
            _subject(p.subject)
            _identity(p.customer)
            verified = _utc(p.verified_at)
            begin = _utc(p.valid_from)
            end = _utc(p.valid_until) if p.valid_until is not None else None
            if end is not None and end <= begin:
                raise ValueError("invalid identity interval")
            if verified <= self.as_of:
                self._links[p.subject].append((begin, end, p.customer))

    def resolve(self, subject, at):
        when = _utc(at)
        if subject is None:
            return None
        _subject(subject)
        if when >= self.as_of:
            return None
        matches = {customer for begin, end, customer in self._links.get(subject, ())
                   if begin <= when and (end is None or when < end)}
        return next(iter(matches)) if len(matches) == 1 else None


@dataclass(frozen=True)
class SubjectVisit:
    subject: Optional[Subject]
    source: str
    at: datetime


@dataclass(frozen=True)
class SubjectRegistration:
    subject: Subject
    at: datetime


@dataclass(frozen=True)
class SubjectPayment:
    provider: str
    order: str
    subject: Optional[Subject]
    at: datetime
    kopecks: int
    state: str


@dataclass(frozen=True)
class SubjectExpense:
    ledger: str
    event: str
    category: str
    at: datetime
    kopecks: int
    state: str
    subject: Optional[Subject] = None
    provider: Optional[str] = None
    order: Optional[str] = None


def calculate_linked(visits, registrations, payments, proofs, *, observed_from, as_of, refunds=None, expenses=None):
    """Return aggregate report only; no subject or canonical IDs in output.

    Registration proofs may predate the observed cohort. Unresolved registration
    rows are omitted and explicitly counted, not classified as new users.
    Late verification can establish prior ownership only if its supplied
    effective interval covers that event; never infer such an interval.
    """
    index = FixtureIdentityIndex(proofs, as_of=as_of)
    resolved_visits = [Visit(index.resolve(v.subject, v.at), v.source, v.at)
                       for v in visits]
    resolved_regs = []
    unresolved_regs = 0
    for r in registrations:
        if _utc(r.at) >= index.as_of:
            continue
        customer = index.resolve(r.subject, r.at)
        if customer is None:
            unresolved_regs += 1
        else:
            resolved_regs.append(Registration(customer, r.at))
    resolved_payments = [Payment(p.provider, p.order, index.resolve(p.subject, p.at),
                                 p.at, p.kopecks, p.state) for p in payments]
    resolved_expenses = None
    if expenses is not None:
        resolved_expenses = []
        for e in expenses:
            if e.category in {"payment_fee", "partner_reward"} and e.subject is not None:
                raise ValueError("order-bound expense must not specify subject")
            resolved_expenses.append(Expense(
                e.ledger, e.event, e.category, e.at, e.kopecks, e.state,
                customer=index.resolve(e.subject, e.at), provider=e.provider, order=e.order
            ))
    result = calculate(resolved_visits, resolved_regs, resolved_payments,
                       observed_from=observed_from, as_of=as_of, refunds=refunds,
                       expenses=resolved_expenses)
    result["unresolved_registration_records"] = unresolved_regs
    result["identity_mode"] = "explicit_fixture_proof_only"
    return result
