"""Reconcile T-Bank orders against local settlement files."""

import argparse
import csv
import json
import os
import re
from pathlib import Path

from analytics.calendar_cash_import import _read_csv, _read_manifest
from analytics.tbank_cash_reconciliation import reconcile_tbank_cash
from analytics.tbank_settlement_export import load_tbank_settlement_debits

_FIELDS = {"order_ids", "refund_files", "fee_files", "expected_refund_ids", "expected_fee_ids"}
_COLUMNS = {"entry_id", "order_id", "bank_payment_id", "source_ref", "currency", "amount_kopecks"}


def load_tbank_cash_statement(connection, manifest_path):
    """Read normalized files and reconcile them with the selected billing orders.

    This legacy manifest is a local selection file, not a cryptographically
    authenticated bank statement. Its amounts remain diagnostic evidence and
    must not be promoted into verified financial totals.
    """
    result = reconcile_tbank_cash(connection, **_load_tbank_cash_inputs(manifest_path))
    return {
        **result,
        # Keep parsed amounts for diagnostics, but never expose computed cash
        # totals as verified while the local manifest and source files are unsigned.
        "cash_refunds_rub": None,
        "payment_fees_rub": None,
        "receipts_after_refunds_rub": None,
        "net_after_fees_rub": None,
        "source_authenticity_verified": False,
        "source_coverage_verified": False,
        "verification_status": "unsigned_local_selection_manifest",
    }


def _load_tbank_cash_inputs(manifest_path):
    manifest_path = Path(manifest_path).resolve()
    manifest_root = manifest_path.parent
    manifest = _read_manifest(manifest_path)
    if not isinstance(manifest, dict) or manifest.keys() - _FIELDS:
        raise ValueError("Invalid T-Bank settlement manifest fields")
    order_ids = manifest.get("order_ids")
    if not isinstance(order_ids, list) or not order_ids:
        raise ValueError("T-Bank manifest requires a nonempty order_ids list")

    outflows = {}
    for kind in ("refund", "fee"):
        files = manifest.get(f"{kind}_files", [])
        if not isinstance(files, list) or not all(isinstance(name, str) and name.strip() for name in files):
            raise ValueError(f"T-Bank {kind}_files must be a list of nonempty file paths")
        entries = []
        for filename in files:
            source_path = (manifest_root / filename).resolve()
            try:
                source_path.relative_to(manifest_root)
            except ValueError:
                raise ValueError("T-Bank manifest files must remain inside the manifest directory") from None
            rows = _read_csv(source_path, _COLUMNS,
                             row_description=f"normalized T-Bank {kind} entries")
            for row in rows:
                if not re.fullmatch(r"[0-9]{1,19}", row["amount_kopecks"]):
                    raise ValueError(f"T-Bank {kind} amount_kopecks must contain only integer kopecks")
                row["amount_kopecks"] = int(row["amount_kopecks"])
            entries.extend(rows)
        outflows[f"{kind}_entries"] = entries
        outflows[f"expected_{kind}_ids"] = manifest.get(f"expected_{kind}_ids")

    return dict(order_ids=order_ids, **outflows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--manifest", help="JSON manifest for normalized T-Bank settlement CSV files")
    inputs.add_argument("--settlement-export", action="append", help="Original T-Bank register CSV (repeatable)")
    args = parser.parse_args(argv)
    dsn = os.environ.get("NABEX_TBANK_BILLING_READ_DSN", "").strip()
    if not dsn:
        parser.error("Set NABEX_TBANK_BILLING_READ_DSN to an authorized read-only billing connection")

    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=5) as connection:
            if args.manifest is not None:
                statement = load_tbank_cash_statement(connection, args.manifest)
            else:
                statement = load_tbank_settlement_debits(connection, args.settlement_export)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    except psycopg.Error:
        parser.exit(1, "T-Bank billing source unavailable\n")
    print(json.dumps(statement, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
