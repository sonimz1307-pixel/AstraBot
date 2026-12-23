"""Build platform totals from a verified FIFO CSV snapshot."""

import csv
from collections import Counter
from datetime import datetime

from analytics.fifo_csv_replay import replay_staging_csv


def read_csv(directory, name):
    with (directory / name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_fifo_snapshot(directory):
    replay = replay_staging_csv(directory)
    accounts = {row["owner"]: row["platform"] for row in read_csv(directory, "accounts.csv")}
    charges = {row["charge"]: row for row in read_csv(directory, "generations.csv")}
    controls = read_csv(directory, "period_platforms.csv")
    if sorted(row["platform"] for row in controls) != ["telegram", "workspace"]:
        raise ValueError("Expected one control row per platform")
    closing = Counter()
    for owner, tokens in replay["closing_balances"].items():
        closing[accounts[owner]] += tokens
    revenue = Counter()
    periods = {
        row["platform"]: (datetime.fromisoformat(row["start_at"]),
                          datetime.fromisoformat(row["end_at_exclusive"]))
        for row in controls
    }
    if len(set(periods.values())) != 1:
        raise ValueError("Platform controls must refer to the same period")
    start, end = next(iter(periods.values()))
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("Invalid snapshot period")
    if set(accounts.values()) - periods.keys():
        raise ValueError("Unsupported snapshot platform")
    if any(datetime.fromisoformat(row["at"]) >= end for row in read_csv(directory, "ledger.csv")):
        raise ValueError("Ledger extends beyond the snapshot")
    for allocation in replay["fifo"]["allocations"]:
        debit = charges[allocation["charge_id"]]
        platform = accounts[debit["owner"]]
        start, end = periods[platform]
        if start <= datetime.fromisoformat(debit["charged_at"]) < end:
            revenue[platform] += allocation["attributed_revenue_rub"]
    for row in controls:
        platform = row["platform"]
        if row["control_pass"] != "True" or closing[platform] != int(row["closing_tokens"]):
            raise ValueError(f"Closing balance differs from period controls: {platform}")
    return {
        "start_at": start.isoformat(),
        "end_at_exclusive": end.isoformat(),
        "rows": [
            {"platform": platform, "closing_tokens": closing[platform],
             "revenue_rub": float(revenue[platform])}
            for platform in periods
        ],
    }
