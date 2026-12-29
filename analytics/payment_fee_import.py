"""Read-only importer for normalized payment processor fee exports.

Accepts exported fee rows in memory. It does not call YooKassa, read secrets,
write to a database, or infer fees from tariffs.
"""
import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from analytics.fx import convert_to_rub

REQUIRED_COLUMNS = (
    "fee_id", "payment_id", "shop_account", "amount", "currency",
    "charged_at", "source_document",
)
FX_COLUMNS = ("rate_to_rub", "rate_date", "rate_source")


def _required(row, field):
    value = (row.get(field) or "").strip()
    if not value:
        raise ValueError(f"Missing required payment fee field: {field}")
    return value


def _amount(value):
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid payment fee amount") from None
    if not result.is_finite() or result < 0:
        raise ValueError("Payment fee must be finite and nonnegative")
    return result


def parse_payment_fee_csv(content):
    """Parse normalized fee CSV; incomplete FX stays pending, never guessed."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Payment fee CSV is empty")
    reader = csv.DictReader(io.StringIO(content))
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)):
        raise ValueError("Duplicate CSV column names")
    missing = [field for field in REQUIRED_COLUMNS if field not in headers]
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(missing))
    present_fx = [field for field in FX_COLUMNS if field in headers]
    if present_fx and len(present_fx) != len(FX_COLUMNS):
        raise ValueError("FX evidence columns must be supplied together")

    result, seen = [], set()
    for line_number, row in enumerate(reader, start=2):
        if not row:
            continue
        if None in row:
            raise ValueError(f"Too many CSV fields at line {line_number}")
        if all(not (value or "").strip() for value in row.values()):
            continue
        fee_id = _required(row, "fee_id")
        if fee_id in seen:
            raise ValueError(f"Duplicate payment fee fee_id at CSV line {line_number}")
        seen.add(fee_id)
        payment_id = _required(row, "payment_id")
        shop_account = _required(row, "shop_account")
        amount = _amount(_required(row, "amount"))
        currency = _required(row, "currency").upper()
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError(f"Invalid currency at CSV line {line_number}")
        charged_text = _required(row, "charged_at")
        try:
            # Keep date-only exports as dates. datetime.fromisoformat accepts
            # YYYY-MM-DD too, but would turn it into a naive midnight timestamp.
            charged_at = date.fromisoformat(charged_text)
        except ValueError:
            try:
                charged_at = datetime.fromisoformat(charged_text.replace("Z", "+00:00"))
                if charged_at.tzinfo is None or charged_at.utcoffset() is None:
                    raise ValueError
            except ValueError:
                raise ValueError(
                    f"Invalid charged_at at CSV line {line_number}; timestamps require a timezone"
                ) from None
        source_document = _required(row, "source_document")
        record = {
            "fee_id": fee_id, "payment_id": payment_id,
            "shop_account": shop_account, "amount": amount,
            "currency": currency, "charged_at": charged_at,
            "source_document": source_document,
            "fx_status": "pending", "amount_rub": None,
        }
        if present_fx:
            evidence = {field: (row.get(field) or "").strip() for field in FX_COLUMNS}
            if all(evidence.values()):
                try:
                    rate_date = date.fromisoformat(evidence["rate_date"])
                except ValueError:
                    raise ValueError(f"Invalid rate_date at CSV line {line_number}") from None
                converted = convert_to_rub(
                    amount=amount, currency=currency,
                    rate_to_rub=evidence["rate_to_rub"],
                    rate_date=rate_date, rate_source=evidence["rate_source"],
                )
                record.update({
                    "rate_to_rub": converted["rate_to_rub"],
                    "rate_date": converted["rate_date"],
                    "rate_source": converted["rate_source"],
                    "amount_rub": converted["amount_rub"],
                    "fx_status": "converted",
                })
            elif any(evidence.values()):
                raise ValueError(f"Incomplete FX evidence at CSV line {line_number}")
        result.append(record)
    return result


def summarize_payment_fees(entries):
    """Aggregate fees only if every imported row has complete FX evidence."""
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Payment fee entries must be a list or tuple")
    seen = set()
    total = Decimal("0.00")
    missing_fee_ids = []
    converted_count = 0
    by_shop = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each payment fee entry must be a mapping")
        fee_id = entry.get("fee_id")
        if not isinstance(fee_id, str) or not fee_id.strip():
            raise ValueError("Each payment fee needs a non-empty fee_id")
        fee_id = fee_id.strip()
        if fee_id in seen:
            raise ValueError("Duplicate payment fee fee_id")
        seen.add(fee_id)
        shop = entry.get("shop_account")
        if not isinstance(shop, str) or not shop.strip():
            raise ValueError("Each payment fee needs a shop_account")
        group = by_shop.setdefault(shop.strip(), {
            "shop_account": shop.strip(), "fee_count": 0,
            "converted_count": 0, "missing_fee_ids": [],
            "total_rub": Decimal("0.00"),
        })
        group["fee_count"] += 1
        if any(entry.get(key) is None for key in ("amount", "currency", "rate_to_rub", "rate_date", "rate_source")):
            missing_fee_ids.append(fee_id)
            group["missing_fee_ids"].append(fee_id)
            continue
        converted = convert_to_rub(
            amount=entry["amount"], currency=entry["currency"],
            rate_to_rub=entry["rate_to_rub"], rate_date=entry["rate_date"],
            rate_source=entry["rate_source"],
        )
        total += converted["amount_rub"]
        converted_count += 1
        group["total_rub"] += converted["amount_rub"]
        group["converted_count"] += 1
    for group in by_shop.values():
        if group["missing_fee_ids"]:
            group["total_rub"] = None
    return {
        "total_rub": None if missing_fee_ids else total,
        "fee_count": len(entries), "converted_count": converted_count,
        "missing_fee_ids": missing_fee_ids,
        "by_shop": sorted(by_shop.values(), key=lambda row: row["shop_account"]),
    }


def reconcile_payment_fees(fee_entries, payment_entries):
    """Match imported fee rows to an independently supplied payment export.

    Validate references, shop, currency and FX evidence. Every selected payment
    needs an explicit fee row (including verified zero fees) for completeness.
    No fee rate is assumed and no records are written.
    """
    if not isinstance(fee_entries, (list, tuple)) or not isinstance(payment_entries, (list, tuple)):
        raise ValueError("Fee and payment entries must be lists or tuples")

    payments = {}
    for payment in payment_entries:
        if not isinstance(payment, dict):
            raise ValueError("Each payment entry must be a mapping")
        payment_id = payment.get("payment_id")
        if not isinstance(payment_id, str) or not payment_id.strip():
            raise ValueError("Each payment needs a non-empty payment_id")
        payment_id = payment_id.strip()
        if payment_id in payments:
            raise ValueError("Duplicate payment_id in payment evidence")
        shop = payment.get("shop_account")
        currency = payment.get("currency")
        if not isinstance(shop, str) or not shop.strip():
            raise ValueError("Each payment needs a shop_account")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency.strip()):
            raise ValueError("Each payment needs a valid currency")
        payments[payment_id] = {
            "payment_id": payment_id,
            "shop_account": shop.strip(),
            "currency": currency.strip().upper(),
        }

    seen_fee_ids = set()
    grouped = {}
    orphan_fee_ids, mismatches = [], []
    for fee in fee_entries:
        if not isinstance(fee, dict):
            raise ValueError("Each fee entry must be a mapping")
        fee_id = fee.get("fee_id")
        payment_id = fee.get("payment_id")
        if not isinstance(fee_id, str) or not fee_id.strip():
            raise ValueError("Each fee needs a non-empty fee_id")
        fee_id = fee_id.strip()
        if fee_id in seen_fee_ids:
            raise ValueError("Duplicate payment fee fee_id")
        seen_fee_ids.add(fee_id)
        if not isinstance(payment_id, str) or not payment_id.strip():
            raise ValueError("Each fee needs a non-empty payment_id")
        payment_id = payment_id.strip()
        payment = payments.get(payment_id)
        if payment is None:
            orphan_fee_ids.append(fee_id)
            continue
        reasons = []
        if fee.get("shop_account") != payment["shop_account"]:
            reasons.append("shop_account_mismatch")
        currency = fee.get("currency")
        if not isinstance(currency, str) or currency.strip().upper() != payment["currency"]:
            reasons.append("currency_mismatch")
        if reasons:
            mismatches.append({"fee_id": fee_id, "payment_id": payment_id, "reasons": reasons})
            continue
        group = grouped.setdefault(payment_id, {
            "payment_id": payment_id, "shop_account": payment["shop_account"],
            "currency": payment["currency"], "fee_ids": [], "fee_count": 0,
            "fee_amount": Decimal("0"), "fee_amount_rub": Decimal("0.00"),
            "fx_complete": True, "missing_fx_fee_ids": [],
        })
        group["fee_ids"].append(fee_id)
        group["fee_count"] += 1
        amount = _amount(fee.get("amount"))
        normalized_currency = (
            fee.get("currency").strip().upper()
            if isinstance(fee.get("currency"), str) else None
        )
        if normalized_currency != payment["currency"]:
            # Currency mismatch is already recorded above; never aggregate it.
            group["fx_complete"] = False
        else:
            group["fee_amount"] += amount
        if fee.get("amount_rub") is None or fee.get("fx_status") != "converted":
            group["fx_complete"] = False
            group["missing_fx_fee_ids"].append(fee_id)
        else:
            converted = convert_to_rub(
                amount=fee.get("amount"), currency=fee.get("currency"),
                rate_to_rub=fee.get("rate_to_rub"), rate_date=fee.get("rate_date"),
                rate_source=fee.get("rate_source"),
            )
            group["fee_amount_rub"] += converted["amount_rub"]

    for group in grouped.values():
        if not group["fx_complete"]:
            group["fee_amount_rub"] = None
    missing_payment_ids = sorted(payments.keys() - grouped.keys())
    references_reconciled = not orphan_fee_ids and not mismatches
    fx_complete = all(group["fx_complete"] for group in grouped.values())
    return {
        "payment_count": len(payments),
        "fee_count": len(fee_entries),
        "matched_payment_count": len(grouped),
        "matched_fee_count": sum(group["fee_count"] for group in grouped.values()),
        "orphan_fee_ids": orphan_fee_ids,
        "mismatches": mismatches,
        "by_payment": sorted(grouped.values(), key=lambda row: row["payment_id"]),
        "is_reconciled": references_reconciled,
        "missing_payment_ids": missing_payment_ids,
        "is_financially_complete": references_reconciled and fx_complete and not missing_payment_ids,
        "fx_complete": fx_complete,
    }
