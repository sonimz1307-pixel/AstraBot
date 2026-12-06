"""Build a calendar cash statement from local normalized settlement exports."""

import argparse
import csv
import json
from pathlib import Path

from analytics.calendar_cash_statement import CASH_CATEGORIES, calendar_cash_statement

_REQUIRED_COLUMNS = {"event_id", "amount_rub"}
_DATE_COLUMNS = {"posted_at", "posted_date_msk"}
_SOURCE_FIELDS = {"coverage_start", "coverage_end", "source_ref", "files"}


def load_calendar_cash_statement(manifest_path, *, start, end):
    """Read caller-verified local exports and return their calendar statement."""
    manifest_path = Path(manifest_path)
    with manifest_path.open(encoding="utf-8-sig") as manifest_file:
        manifest = json.load(manifest_file, object_pairs_hook=_unique_json_object)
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
        for filename in files:
            entries.extend(_read_settlements(manifest_path.parent / filename))
        sources[category] = dict(coverage_start=source["coverage_start"], coverage_end=source["coverage_end"],
                                 source_ref=source["source_ref"], entries=entries)
    return calendar_cash_statement(start=start, end=end, sources=sources)


def _read_settlements(path):
    with path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file, strict=True)
        headers = reader.fieldnames or []
        fields = set(headers)
        if (len(fields) != len(headers) or not _REQUIRED_COLUMNS <= fields or not fields & _DATE_COLUMNS
                or fields.difference(_REQUIRED_COLUMNS | _DATE_COLUMNS)):
            raise ValueError(f"{path}: expected event_id, amount_rub and posting date columns")

        entries = []
        for row in reader:
            if row.keys() != fields or any(value is None for value in row.values()):
                raise ValueError(f"{path}:{reader.line_num}: unexpected number of CSV fields")
            normalized = {key: value.strip() for key, value in row.items()}
            if not any(normalized.values()):
                continue
            dates = {key: normalized[key] for key in fields & _DATE_COLUMNS if normalized[key]}
            if len(dates) != 1 or not all(normalized[key] for key in _REQUIRED_COLUMNS):
                raise ValueError(f"{path}:{reader.line_num}: expected event ID, amount and one posting date")
            entries.append(dict(event_id=normalized["event_id"], amount_rub=normalized["amount_rub"], **dates))
    return entries


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON manifest key: {key}")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="JSON manifest for verified settlement CSV files")
    parser.add_argument("--start", required=True, help="First day of the report in Moscow, YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Exclusive end date in Moscow, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        result = load_calendar_cash_statement(args.manifest, start=args.start, end=args.end)
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
