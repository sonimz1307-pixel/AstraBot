"""Replay the synthetic staging export using only anonymized CSV records."""

import csv
from collections import Counter
from datetime import datetime
from pathlib import Path

from analytics.token_revenue_attribution import attribute_paid_token_revenue


def require(condition, message):
    if not condition:
        raise ValueError(message)


def replay_staging_csv(root):
    """Validate a zero-opening synthetic snapshot and replay it without a database."""
    root = Path(root)
    def read(name):
        with (root / name).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def indexed(name, field):
        rows = {}
        for row in read(name):
            key = row[field]
            require(key and key not in rows, f"Missing or duplicate {field} in {name}: {key}")
            rows[key] = row
        return rows

    accounts = indexed("accounts.csv", "owner")
    owners = {key: index for index, key in enumerate(accounts, start=1)}
    controls = indexed("control_totals.csv", "owner")
    require(accounts.keys() == controls.keys(), "Account coverage mismatch")
    ledger = indexed("ledger.csv", "entry")
    balances = {key: int(row["opening_tokens"]) for key, row in accounts.items()}
    require(not any(balances.values()), "This export requires a fully known zero opening")
    movement_fields = {
        "purchase": ("purchased", 1), "bonus": ("bonuses", 1), "debit": ("debited", -1),
        "transfer_out": ("transferred_out", -1), "transfer_in": ("transferred_in", 1), "refund": ("refunded", 1),
    }
    movement_totals = {key: Counter() for key in accounts}
    ledger_counts = Counter()
    timed_entries = []
    seen_times = set()
    for row in ledger.values():
        at = datetime.fromisoformat(row["at"])
        require(at.tzinfo is not None and at.utcoffset() is not None, "Ledger timestamps require a time zone")
        owner_time = (row["owner"], at)
        require(owner_time not in seen_times, "Ledger has ambiguous same-owner event timestamps")
        seen_times.add(owner_time)
        timed_entries.append((at, row))
    for _, row in sorted(timed_entries, key=lambda event: event[0]):
        owner, kind, delta = row["owner"], row["kind"], int(row["delta_tokens"])
        require(owner in accounts and kind in movement_fields, "Ledger contains unclassified entries")
        field, sign = movement_fields[kind]
        require(delta * sign > 0, f"Unexpected ledger movement sign: {row['entry']}")
        movement_totals[owner][field] += delta * sign
        ledger_counts[owner] += 1
        balances[owner] += delta
        require(balances[owner] >= 0, "Negative intermediate balance")
    for key, balance in balances.items():
        control = controls[key]
        require(int(control["opening_tokens"]) == int(accounts[key]["opening_tokens"])
                and int(control["ledger_rows"]) == ledger_counts[key]
                and int(control["unclassified_rows"]) == 0, f"Ledger coverage differs from controls for {key}")
        for field, _ in movement_fields.values():
            require(int(control[field]) == movement_totals[key][field],
                    f"Ledger movement totals differ from controls for {key}: {field}")
        require(control["control_pass"] == "True" and balance == int(accounts[key]["closing_tokens"])
                == int(control["calculated_closing"]) == int(control["recorded_closing"])
                == int(control["expected_closing"]), f"Closing balance mismatch for {key}")

    classified = set()

    def match(entry_id, kind, owner, delta, at, ref=None):
        require(entry_id in ledger, f"Missing ledger entry: {entry_id}")
        entry = ledger[entry_id]
        require(entry_id not in classified and (entry["kind"], entry["owner"], int(entry["delta_tokens"]), entry["at"])
                == (kind, owner, delta, at) and (ref is None or entry["reference"] == ref),
                f"Event differs from ledger: {entry_id}")
        classified.add(entry_id)

    purchases = []
    for p in read("payments.csv"):
        require(p["currency"] == "RUB" and p["status"] == "applied", "Unsupported payment evidence")
        match(p["credit_entry"], "purchase", p["owner"], int(p["tokens"]), p["credited_at"])
        purchases.append(dict(payment_id=p["payment"], user_id=owners[p["owner"]], tokens=int(p["tokens"]),
                              amount_rub=p["amount_rub"], credited_at=datetime.fromisoformat(p["credited_at"])))

    debits = {}
    for d in read("generations.csv"):
        match(d["debit_entry"], "debit", d["owner"], -int(d["tokens"]), d["charged_at"], d["charge"])
        require(d["charge"] not in debits, "Duplicate charge reference")
        debits[d["charge"]] = d

    refunds = []
    for r in read("refunds.csv"):
        match(r["refund_entry"], "refund", r["recipient"], int(r["tokens"]), r["refunded_at"], r["refund"])
        ledger_refund = ledger[r["refund_entry"]]
        direct_charge = ledger_refund["reference"] if ledger_refund["reference"] in debits else None
        documented_charge = ledger_refund.get("confirmed_charge")
        require(r["original_charge"] in debits and r["original_charge"] == (direct_charge or documented_charge)
                and (not documented_charge or documented_charge == r["original_charge"]),
                "Refund does not match the original charge in ledger evidence")
        require(debits[r["original_charge"]]["owner"] == r["charge_owner"], "Refund charge owner mismatch")
        expected_status = "same_balance" if r["recipient"] == r["charge_owner"] else "confirmed_cross_balance"
        require(r["evidence_status"] == expected_status, "Unconfirmed refund")
        refunds.append(dict(charge_id=r["original_charge"], user_id=owners[r["recipient"]], tokens=int(r["tokens"]),
                            refunded_at=datetime.fromisoformat(r["refunded_at"]), refund_event_id=r["refund_entry"]))

    transfers = []
    for t in read("transfers.csv"):
        tokens = int(t["tokens"])
        match(t["debit_entry"], "transfer_out", t["source"], -tokens, t["transferred_at"], t["transfer"])
        match(t["credit_entry"], "transfer_in", t["target"], tokens, t["transferred_at"], t["transfer"])
        require(accounts[t["target"]]["linked_telegram"] == t["source"], "Transfer identity mismatch")
        transfers.append(dict(transfer_id=t["transfer"], source_user_id=owners[t["source"]],
                              target_user_id=owners[t["target"]], tokens=tokens,
                              transferred_at=datetime.fromisoformat(t["transferred_at"])))

    bonuses = []
    for entry in ledger.values():
        if entry["kind"] == "bonus":
            match(entry["entry"], "bonus", entry["owner"], int(entry["delta_tokens"]), entry["at"])
            bonuses.append(dict(bonus_id=entry["entry"], user_id=owners[entry["owner"]],
                                tokens=int(entry["delta_tokens"]), credited_at=datetime.fromisoformat(entry["at"])))
    require(classified == ledger.keys(), "Ledger contains unclassified entries")
    for d in debits.values():
        require(d["status"] == "success" or (d["status"] == "failed" and sum(
            r["tokens"] for r in refunds if r["charge_id"] == d["charge"]) == int(d["tokens"])),
            "Failed debit has no complete refund")

    result = attribute_paid_token_revenue(
        paid_topups=purchases, token_refunds=refunds, bonus_credits=bonuses, verified_balance_transfers=transfers,
        token_debits=[dict(charge_id=d["charge"], user_id=owners[d["owner"]], model=d["model"],
                           tokens=int(d["tokens"]), charged_at=datetime.fromisoformat(d["charged_at"]))
                      for d in debits.values()],
    )
    require(result["unattributed_tokens"] == 0, "Replay has unattributed tokens")
    require(sum(balances.values()) == result["unconsumed_paid_tokens"] + result["unconsumed_bonus_tokens"],
            "Total closing FIFO lots do not match the closing ledger")
    return {"closing_balances": balances, "ledger_rows": len(classified), "fifo": result}
