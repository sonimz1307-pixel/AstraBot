"""Build a calendar cash statement from local normalized settlement exports."""

import argparse
import csv
import json
from pathlib import Path

from analytics.calendar_cash_statement import CASH_CATEGORIES, calendar_cash_statement
from analytics.yookassa_payout_reconciliation import reconcile_yookassa_payouts
from analytics.yookassa_registry import parse_yookassa_registry

_REQUIRED_COLUMNS = {"event_id", "amount_rub"}
_DATE_COLUMNS = {"posted_at", "posted_date_msk"}
_COVERAGE_FIELDS = {"coverage_start", "coverage_end", "source_ref", "control_entry_count", "control_total_rub"}
_SOURCE_FIELDS = _COVERAGE_FIELDS | {"files"}
_PAYOUT_FIELDS = {"shop_id", "payout_id", "source_ref"}
_PAYOUT_MANIFEST_FIELDS = {"registries", "allocations_file", "bank_postings_file", "coverage"}


def load_calendar_cash_statement(manifest_path=None, *, start, end, yookassa_manifest_path=None):
    """Read verified local exports and optionally reconcile YooKassa payouts."""
    if manifest_path is None and yookassa_manifest_path is None:
        raise ValueError("At least one calendar or YooKassa payout manifest is required")
    sources = _load_calendar_sources(manifest_path) if manifest_path is not None else {}
    if yookassa_manifest_path is not None:
        yookassa_sources = _load_yookassa_sources(yookassa_manifest_path)
        if sources.keys() & yookassa_sources.keys():
            raise ValueError("A category cannot be loaded from both manifests")
        sources.update(yookassa_sources)
    return calendar_cash_statement(start=start, end=end, sources=sources)


def _load_calendar_sources(manifest_path):
    manifest_path = Path(manifest_path)
    manifest = _read_manifest(manifest_path)
    if not isinstance(manifest, dict) or set(manifest).difference(CASH_CATEGORIES):
        raise ValueError("Manifest must be an object keyed by cash statement category")

    sources = {}
    for category, source in manifest.items():
        if not isinstance(source, dict) or source.keys() != _SOURCE_FIELDS:
            raise ValueError(f"Manifest category {category} requires coverage dates, source_ref and files")
        files = source["files"]
        if not isinstance(files, list) or not files or not all(isinstance(name, str) and name.strip() for name in files):
            raise ValueError(f"Manifest category {category} requires at least one normalized CSV file")
        entries = []
        resolved_sources = set()
        source_paths = [
            _unique_source_path(manifest_path.parent, filename, resolved_sources)
            for filename in files
        ]
        for source_path in source_paths:
            entries.extend(_read_csv(source_path, _REQUIRED_COLUMNS,
                                     require_posting_date=True,
                                     row_description="event ID, amount and one posting date"))
        sources[category] = dict(coverage_start=source["coverage_start"], coverage_end=source["coverage_end"],
                                 source_ref=source["source_ref"],
                                 control_entry_count=source["control_entry_count"],
                                 control_total_rub=source["control_total_rub"], entries=entries)
    return sources


def _load_yookassa_sources(manifest_path):
    manifest_path = Path(manifest_path)
    manifest = _read_manifest(manifest_path)
    if not isinstance(manifest, dict) or manifest.keys() != _PAYOUT_MANIFEST_FIELDS:
        raise ValueError("YooKassa payout manifest requires registries, allocations_file, bank_postings_file and coverage")
    if not isinstance(manifest["registries"], list) or not manifest["registries"]:
        raise ValueError("YooKassa payout manifest requires at least one operation registry")

    folder = manifest_path.parent
    resolved_sources = set()
    registries = []
    for spec in manifest["registries"]:
        if not isinstance(spec, dict) or spec.keys() != {"file", "kind", "shop_id"}:
            raise ValueError("Each YooKassa registry requires file, kind and shop_id")
        source_path = _unique_source_path(folder, spec["file"], resolved_sources)
        content = source_path.read_text(encoding="utf-8-sig")
        registries.append(parse_yookassa_registry(content, kind=spec["kind"], shop_id=spec["shop_id"]))

    allocations_path = _unique_source_path(folder, manifest["allocations_file"], resolved_sources)
    bank_path = _unique_source_path(folder, manifest["bank_postings_file"], resolved_sources)
    allocations = _read_allocations(allocations_path)
    bank = _read_csv(bank_path,
                     _PAYOUT_FIELDS | {"bank_entry_id", "amount_rub"}, require_posting_date=True,
                     row_description="bank posting details and one posting date")
    entries = reconcile_yookassa_payouts(registries, payout_allocations=allocations,
                                        bank_postings=bank)["entries_by_category"]
    coverage = manifest["coverage"]
    payout_coverage_fields = _COVERAGE_FIELDS
    if not isinstance(coverage, dict) or coverage.keys() != entries.keys():
        raise ValueError("YooKassa coverage must match the categories from the selected registries")
    for source in coverage.values():
        if not isinstance(source, dict) or source.keys() != payout_coverage_fields:
            raise ValueError("Each YooKassa coverage entry requires coverage dates and source_ref")
    return {
        category: dict(**coverage[category], entries=rows)
        for category, rows in entries.items()
    }


def _read_allocations(path):
    rows = _read_csv(path, _PAYOUT_FIELDS | {"kind", "operation_id"}, row_description="payout allocation details")
    grouped = {}
    for row in rows:
        kind = row["kind"]
        if kind not in ("payment", "refund"):
            raise ValueError("Payout allocation kind must be payment or refund")
        key = (row["shop_id"], row["payout_id"])
        payout = grouped.setdefault(key, dict(shop_id=row["shop_id"], payout_id=row["payout_id"],
                                              source_ref=row["source_ref"], payment_ids=[], refund_ids=[]))
        if payout["source_ref"] != row["source_ref"]:
            raise ValueError("Payout allocation rows disagree on the source reference")
        payout[f"{kind}_ids"].append(row["operation_id"])
    return list(grouped.values())


def _source_path(folder, filename):
    """Resolve a manifest path without allowing traversal or symlink escape."""
    if (not isinstance(filename, str) or not filename.strip()
            or filename != filename.strip()):
        raise ValueError("Financial source paths must be canonical nonempty relative paths")
    candidate = Path(filename)
    if candidate.is_absolute():
        raise ValueError("Absolute financial source paths are not allowed")
    root = Path(folder).resolve()
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError("Financial source path escapes its manifest directory") from None
    if resolved == root:
        raise ValueError("Financial source path must identify a file")
    if not resolved.is_file():
        raise ValueError("Financial source path must identify an existing regular file")
    return resolved


def _unique_source_path(folder, filename, seen_paths):
    resolved = _source_path(folder, filename)
    if resolved in seen_paths:
        raise ValueError("A financial source file cannot be reused under multiple manifest entries")
    seen_paths.add(resolved)
    return resolved


def _read_csv(path, required, *, row_description, require_posting_date=False):
    with path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file, strict=True)
        headers = reader.fieldnames or []
        fields = set(headers)
        date_columns = fields & _DATE_COLUMNS if require_posting_date else set()
        if (len(fields) != len(headers) or fields != (required | date_columns)
                or (require_posting_date and not date_columns)):
            raise ValueError(f"{path}: invalid columns for {row_description}")

        entries = []
        for row in reader:
            if row.keys() != fields or any(value is None for value in row.values()):
                raise ValueError(f"{path}:{reader.line_num}: unexpected number of CSV fields")
            normalized = {key: value.strip() for key, value in row.items()}
            if not any(normalized.values()):
                continue
            dates = {key: normalized[key] for key in date_columns if normalized[key]}
            if (require_posting_date and len(dates) != 1) or not all(normalized[key] for key in required):
                raise ValueError(f"{path}:{reader.line_num}: expected {row_description}")
            entries.append({key: value for key, value in normalized.items() if key in required or key in dates})
    return entries


def _read_manifest(path):
    with path.open(encoding="utf-8-sig") as file:
        return json.load(file, object_pairs_hook=_unique_json_object)


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON manifest key: {key}")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", help="JSON manifest for verified settlement CSV files")
    parser.add_argument("--yookassa-payouts", help="JSON manifest for verified YooKassa payout evidence")
    parser.add_argument("--start", required=True, help="First day of the report in Moscow, YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Exclusive end date in Moscow, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        result = load_calendar_cash_statement(args.manifest, start=args.start, end=args.end,
                                              yookassa_manifest_path=args.yookassa_payouts)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
