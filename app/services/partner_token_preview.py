"""Offline preview only. Input is a reconciled snapshot, never raw dashboard rows.

Use integer kopecks, canonical account IDs and provider payment IDs.
net_paid_tokens excludes bonuses and reversals. net_commission_kop is the
remaining historical commission after refunds, before partner payouts.
Each paid allocation must be traceable to a commission. Do not invent FIFO.
"""
from collections import Counter
from fractions import Fraction


def natural(n):
    if type(n) is not int or n < 0:
        raise ValueError("expected nonnegative integer")
    return n


def account(n):
    if not natural(n):
        raise ValueError("missing account")
    return n


def reward(net_paid_tokens):
    return Fraction(natural(net_paid_tokens), 10)


def key(row):
    fields = (row["provider"], row["payment_id"])
    if any(type(x) is not str or not x.strip() for x in fields):
        raise ValueError("missing payment identity")
    return fields[0].strip().lower(), fields[1].strip()


def preview(snapshot):
    if snapshot.get("complete") is not True:
        raise ValueError("incomplete snapshot")
    profiles = snapshot["partners"]
    groups = {account(p["id"]): [] for p in profiles}
    if len(groups) != len(profiles):
        raise ValueError("duplicate account")
    counts = Counter()
    for row in snapshot["commissions"]:
        groups[account(row["partner_id"])].append(row)
        counts[key(row)] += 1
    return [summarize(p, groups[p["id"]], counts) for p in profiles]


def summarize(p, rows, counts):
    issues = set()
    total = settled = 0
    tokens = Fraction()
    if p.get("verified") is not True:
        issues.add("unverified_balance")
    if natural(p["pending_kop"]):
        issues.add("open_payout")
    for row in rows:
        if counts[key(row)] != 1:
            issues.add("duplicate_payment")
        if row.get("verified") is not True:
            issues.add("unverified_payment_or_refund")
        if account(row["buyer_id"]) == p["id"]:
            issues.add("self_referral")
        amount = natural(row["net_commission_kop"])
        paid = natural(row["allocated_paid_kop"])
        total += amount
        settled += paid
        n = row.get("net_paid_tokens")
        if type(n) is not int or n < 0 or bool(n) != bool(amount):
            issues.add("unresolved_tokens")
        elif paid > amount:
            issues.add("overpaid")
        elif amount:
            tokens += reward(n) * Fraction(amount - paid, amount)
    if (total != natural(p["earned_kop"]) or settled != natural(p["paid_kop"])
            or total - settled != natural(p["available_kop"]) + p["pending_kop"]):
        issues.add("balance_mismatch")
    return dict(partner_id=p["id"], issues=sorted(issues),
                whole_tokens=None if issues else int(tokens),
                remainder=None if issues else str(tokens % 1))
