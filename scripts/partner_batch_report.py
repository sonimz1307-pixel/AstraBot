"""Offline: python -m scripts.partner_batch_report export.json [reconciled.json]

Export is the single JSON value returned by partner_batch_export.sql.
Optional independent evidence uses partner_token_preview fields plus snapshot_id,
commission_id and bonus_tokens per purchase. Never send this report to a wallet.
"""
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sys
from uuid import UUID

from app.services.partner_token_preview import account, natural, preview


def money(value):
    if isinstance(value, bool):
        raise ValueError("invalid amount")
    n = Decimal(str(value)) * 100
    if not n.is_finite() or n < 0 or int(n) != n:
        raise ValueError("invalid kopecks")
    return int(n)


def batch(export, evidence=None):
    if not export.get("snapshot_id") or not export.get("partners"):
        raise ValueError("missing snapshot or empty scope")
    index = {}
    for p in export["partners"]:
        uid = account(p["partner_id"])
        if uid in index or natural(p["expected_rows"]) != len(export["partners"]):
            raise ValueError("duplicate or missing partner")
        index[uid] = p
    if natural(export["commission_count"]) != len(export["commissions"]):
        raise ValueError("incomplete commission export")
    purchases = {}
    groups = defaultdict(list)
    for c in export["commissions"]:
        cid = str(UUID(c["commission_id"]))
        uid = account(c["partner_id"])
        if cid in purchases or uid not in index:
            raise ValueError("duplicate or orphan commission")
        purchases[cid] = c
        groups[uid].append(cid)
    issues = defaultdict(set)
    for uid, p in index.items():
        if len(groups[uid]) != natural(p["commission_count"]):
            raise ValueError("incomplete partner history")
        if p["next_check"] not in ("check_allocations", "check_refunds_and_bonuses"):
            issues[uid].add("preflight_review")
        for field in ("unmatched", "orders_without_commission"):
            if natural(p[field]):
                issues[uid].add(field)
        if p["pending_payout_balance_rub"] != 0:
            issues[uid].add("check_open_payout")
    estimates = {}
    if evidence is not None:
        if evidence["snapshot_id"] != export["snapshot_id"]:
            raise ValueError("different snapshot")
        estimates = {r["partner_id"]: r for r in preview(evidence)}
        if estimates.keys() != index.keys():
            raise ValueError("different partner scope")
        for profile in evidence["partners"]:
            uid = profile["id"]
            for field, proof in (("available_balance_rub", "available_kop"),
                                 ("pending_payout_balance_rub", "pending_kop"),
                                 ("paid_total_rub", "paid_kop")):
                if index[uid][field] is None or money(index[uid][field]) != profile[proof]:
                    issues[uid].add("balance_changed")
        seen = set()
        for row in evidence["commissions"]:
            cid = str(UUID(row["commission_id"]))
            original = purchases.get(cid)
            if cid in seen or original is None or original["partner_id"] != row["partner_id"]:
                raise ValueError("different commission scope")
            seen.add(cid)
            uid = row["partner_id"]
            if row["provider"] not in ("tbank", "yookassa"):
                issues[uid].add("unknown_provider")
            if any(row[k] != original[k] for k in ("buyer_id", "provider", "payment_id")):
                issues[uid].add("payment_identity_changed")
            net, bonus = row.get("net_paid_tokens"), row.get("bonus_tokens")
            if (type(net) is not int or type(bonus) is not int or bonus < 0
                    or type(original["purchased_tokens"]) is not int
                    or original["purchased_tokens"] != bonus + net):
                issues[uid].add("token_split_or_refund")
            if original["commission_rub"] is None or money(original["commission_rub"]) != row["net_commission_kop"]:
                issues[uid].add("commission_changed")
        if seen != purchases.keys():
            raise ValueError("missing evidence")
    rows = []
    for uid in sorted(index):
        estimate = estimates.get(uid)
        if estimate is None:
            issues[uid].add("missing_reconciliation")
        else:
            issues[uid].update(estimate["issues"])
        rows.append(dict(partner_id=uid, purchases=len(groups[uid]),
                         issues=sorted(issues[uid]),
                         whole_tokens=None if issues[uid] else estimate["whole_tokens"],
                         remainder=None if issues[uid] else estimate["remainder"]))
    return dict(preview_only=True, snapshot_id=export["snapshot_id"], partners=len(rows),
                review=sum(bool(r["issues"]) for r in rows),
                issue_counts=dict(Counter(k for r in rows for k in r["issues"])),
                subtotal_whole_tokens=sum(r["whole_tokens"] or 0 for r in rows),
                rows=rows)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Expected export.json and optional reconciled.json")
    print(json.dumps(batch(*(json.loads(Path(p).read_text(), parse_float=Decimal)
                            for p in sys.argv[1:])), indent=2))
