"""Read-only importer for normalized provider cost CSV exports.

This module does not call provider APIs or write to a database. It accepts
invoice/usage-export rows after a human or upstream export step and preserves
the source document and generation reference for auditability.
"""
import csv
import io
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation

from analytics.fx import convert_to_rub

REQUIRED_COLUMNS = (
    "entry_id", "provider", "model", "generation_ref", "amount", "currency",
    "incurred_at", "source_document",
)
OPTIONAL_FX_COLUMNS = ("rate_to_rub", "rate_date", "rate_source")


def _required(row, field):
    value = (row.get(field) or "").strip()
    if not value:
        raise ValueError(f"Missing required provider cost field: {field}")
    return value


def _amount(value):
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid provider cost amount") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError("Provider cost amount must be finite and nonnegative")
    return amount


def parse_provider_cost_csv(content):
    """Parse normalized CSV; missing FX is retained as pending, never guessed.

    Required columns: entry_id, provider, model, generation_ref, amount,
    currency, incurred_at, source_document.
    Optional FX columns must be supplied together. Dates are ISO-8601.
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Provider cost CSV is empty")
    reader = csv.DictReader(io.StringIO(content))
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)):
        raise ValueError("Duplicate CSV column names")
    missing = [field for field in REQUIRED_COLUMNS if field not in headers]
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(missing))
    present_fx = [field for field in OPTIONAL_FX_COLUMNS if field in headers]
    if present_fx and len(present_fx) != len(OPTIONAL_FX_COLUMNS):
        raise ValueError("FX evidence columns must be supplied together")

    rows, seen = [], set()
    for line_number, row in enumerate(reader, start=2):
        if not row:
            continue
        if None in row:
            raise ValueError(f"Too many CSV fields at line {line_number}")
        if all(not (value or "").strip() for value in row.values()):
            continue
        entry_id = _required(row, "entry_id")
        if entry_id in seen:
            raise ValueError(f"Duplicate provider cost entry_id at CSV line {line_number}")
        seen.add(entry_id)
        provider = _required(row, "provider").lower()
        model = _required(row, "model")
        generation_ref = _required(row, "generation_ref")
        amount = _amount(_required(row, "amount"))
        currency = _required(row, "currency").upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError(f"Invalid currency at CSV line {line_number}")
        incurred_text = _required(row, "incurred_at")
        try:
            incurred_at = datetime.fromisoformat(incurred_text.replace("Z", "+00:00"))
        except ValueError:
            try:
                incurred_at = date.fromisoformat(incurred_text)
            except ValueError:
                raise ValueError(f"Invalid incurred_at at CSV line {line_number}") from None
        source_document = _required(row, "source_document")

        record = {
            "entry_id": entry_id,
            "provider": provider,
            "model": model,
            "generation_ref": generation_ref,
            "amount": amount,
            "currency": currency,
            "incurred_at": incurred_at,
            "source_document": source_document,
            "fx_status": "pending",
            "amount_rub": None,
        }
        if present_fx:
            fx_values = {field: (row.get(field) or "").strip() for field in OPTIONAL_FX_COLUMNS}
            if all(fx_values.values()):
                try:
                    rate_date = date.fromisoformat(fx_values["rate_date"])
                except ValueError:
                    raise ValueError(f"Invalid rate_date at CSV line {line_number}") from None
                converted = convert_to_rub(
                    amount=amount,
                    currency=currency,
                    rate_to_rub=fx_values["rate_to_rub"],
                    rate_date=rate_date,
                    rate_source=fx_values["rate_source"],
                )
                record.update({
                    "rate_to_rub": converted["rate_to_rub"],
                    "rate_date": converted["rate_date"],
                    "rate_source": converted["rate_source"],
                    "amount_rub": converted["amount_rub"],
                    "fx_status": "converted",
                })
            elif any(fx_values.values()):
                raise ValueError(f"Incomplete FX evidence at CSV line {line_number}")
        rows.append(record)
    return rows
