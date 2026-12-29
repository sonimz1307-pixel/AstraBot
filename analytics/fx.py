"""Explicit, auditable currency conversion for financial analytics.

Rates are RUB per one unit of source currency and must come from a
caller-supplied authoritative source. This module never fetches or guesses FX.
"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def convert_to_rub(amount, currency, rate_to_rub, rate_date, rate_source):
    if isinstance(amount, bool) or isinstance(rate_to_rub, bool):
        raise ValueError("Invalid monetary amount or exchange rate")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Currency must be an uppercase ISO-style code")
    if type(rate_date) is not date:
        raise ValueError("An explicit exchange-rate date is required")
    if not isinstance(rate_source, str) or not rate_source.strip():
        raise ValueError("An exchange-rate source is required")
    try:
        original = Decimal(str(amount))
        rate = Decimal(str(rate_to_rub))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid monetary amount or exchange rate") from None
    if not original.is_finite() or original < 0:
        raise ValueError("Amount must be finite and nonnegative")
    if not rate.is_finite() or rate <= 0:
        raise ValueError("Exchange rate must be finite and positive")
    if currency == "RUB" and rate != Decimal("1"):
        raise ValueError("RUB amounts require an identity exchange rate of 1")
    converted = (original * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {"amount": original, "currency": currency, "rate_to_rub": rate,
            "rate_date": rate_date, "rate_source": rate_source.strip(),
            "amount_rub": converted}


def sum_provider_costs_rub(entries):
    """Sum provider costs only when every entry has complete FX evidence."""
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Cost entries must be a list or tuple")
    seen, converted_entries, missing_ids = set(), [], []
    total = Decimal("0.00")
    required = ("amount", "currency", "rate_to_rub", "rate_date", "rate_source")
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each cost entry must be a mapping")
        entry_id = entry.get("entry_id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError("Each cost entry needs a non-empty entry_id")
        entry_id = entry_id.strip()
        if entry_id in seen:
            raise ValueError("Duplicate provider cost entry_id")
        seen.add(entry_id)
        if any(entry.get(field) is None for field in required):
            missing_ids.append(entry_id)
            continue
        result = convert_to_rub(amount=entry["amount"], currency=entry["currency"],
            rate_to_rub=entry["rate_to_rub"], rate_date=entry["rate_date"],
            rate_source=entry["rate_source"])
        converted_entries.append({"entry_id": entry_id, **result})
        total += result["amount_rub"]
    return {"total_rub": None if missing_ids else total,
            "converted_entries": converted_entries, "missing_entry_ids": missing_ids,
            "entry_count": len(entries), "converted_count": len(converted_entries)}

def group_provider_costs_rub(entries):
    """Return evidenced RUB totals by provider/model without hiding unknown FX."""
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Cost entries must be a list or tuple")
    totals = sum_provider_costs_rub(entries)
    groups = {}
    converted_by_id = {row["entry_id"]: row for row in totals["converted_entries"]}
    missing_ids = set(totals["missing_entry_ids"])
    for entry in entries:
        entry_id = entry["entry_id"].strip()
        provider = entry.get("provider")
        model = entry.get("model")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("Each cost entry needs a provider")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Each cost entry needs a model")
        key = (provider.strip().lower(), model.strip())
        group = groups.setdefault(key, {
            "provider": key[0], "model": key[1], "entry_count": 0,
            "converted_count": 0, "missing_entry_ids": [], "total_rub": Decimal("0.00"),
        })
        group["entry_count"] += 1
        if entry_id in missing_ids:
            group["missing_entry_ids"].append(entry_id)
            continue
        group["converted_count"] += 1
        group["total_rub"] += converted_by_id[entry_id]["amount_rub"]

    result_groups = []
    for group in groups.values():
        if group["missing_entry_ids"]:
            group["total_rub"] = None
        result_groups.append(group)
    result_groups.sort(key=lambda item: (item["provider"], item["model"].casefold()))
    return {
        "total_rub": totals["total_rub"],
        "groups": result_groups,
        "missing_entry_ids": totals["missing_entry_ids"],
        "entry_count": totals["entry_count"],
        "converted_count": totals["converted_count"],
    }
