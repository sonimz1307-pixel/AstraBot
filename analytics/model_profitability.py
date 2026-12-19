"""Evidence-based profitability by model.

Only explicitly model-attributed RUB amounts are accepted. Missing source data
stays unknown; this module never allocates shared fees or invents revenue.
"""
from decimal import Decimal, InvalidOperation


def _money(value, field):
    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Invalid {field}") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"Invalid {field}")
    return amount


def _collect(entries, id_field, amount_field, model_field, label):
    if entries is None:
        return None
    if not isinstance(entries, (list, tuple)):
        raise ValueError(f"{label} entries must be a list or tuple")
    totals, seen = {}, set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"Each {label} entry must be a mapping")
        entry_id = entry.get(id_field)
        model = entry.get(model_field)
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError(f"Each {label} entry needs a stable ID")
        entry_id = entry_id.strip()
        if entry_id in seen:
            raise ValueError(f"Duplicate {label} entry ID")
        seen.add(entry_id)
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"Each {label} entry needs a model")
        model = model.strip()
        amount = _money(entry.get(amount_field), amount_field)
        group = totals.setdefault(model, {"amount": Decimal("0.00"), "count": 0, "missing_ids": []})
        group["count"] += 1
        if amount is None:
            group["missing_ids"].append(entry_id)
        else:
            group["amount"] += amount
    return totals


def calculate_model_profitability(*, revenue_entries, provider_cost_entries, payment_fee_entries=None):
    """Calculate model contribution only where every supplied source is complete.

    revenue_entries=None means revenue attribution is unavailable; [] means a
    verified empty source. Cost and fee inputs follow the same distinction.
    Shared payment fees must not be passed until explicitly attributed to a
    model by source evidence.
    """
    revenue = _collect(revenue_entries, "revenue_id", "amount_rub", "model", "revenue")
    costs = _collect(provider_cost_entries, "entry_id", "amount_rub", "model", "provider cost")
    fees = _collect(payment_fee_entries, "fee_id", "amount_rub", "model", "payment fee")
    models = sorted(set(revenue or {}) | set(costs or {}) | set(fees or {}), key=str.casefold)
    results = []
    for model in models:
        rev = (revenue or {}).get(model)
        cost = (costs or {}).get(model)
        fee = (fees or {}).get(model)
        missing = []
        if revenue is None:
            missing.append("revenue_source")
        elif rev is None:
            missing.append("model_revenue")
        elif rev["missing_ids"]:
            missing.extend(f"revenue:{item}" for item in rev["missing_ids"])
        if costs is None:
            missing.append("provider_cost_source")
        elif cost is None:
            missing.append("model_provider_cost")
        elif cost["missing_ids"]:
            missing.extend(f"provider_cost:{item}" for item in cost["missing_ids"])
        if payment_fee_entries is None:
            missing.append("model_payment_fee_attribution")
        elif fee is None and payment_fee_entries:
            missing.append("model_payment_fee_attribution")
        elif fee is not None and fee["missing_ids"]:
            missing.extend(f"payment_fee:{item}" for item in fee["missing_ids"])

        revenue_total = None if rev is None or rev["missing_ids"] else rev["amount"]
        cost_total = None if cost is None or cost["missing_ids"] else cost["amount"]
        fee_total = (
            None if payment_fee_entries is None
            else Decimal("0.00") if fee is None and not payment_fee_entries
            else None if fee is None or fee["missing_ids"]
            else fee["amount"]
        )
        contribution = None
        margin = None
        if not missing:
            contribution = revenue_total - cost_total - fee_total
            if revenue_total:
                margin = contribution / revenue_total * Decimal("100")
        results.append({
            "model": model,
            "revenue_rub": revenue_total,
            "provider_cost_rub": cost_total,
            "payment_fees_rub": fee_total,
            "contribution_rub": contribution,
            "margin_pct": margin,
            "revenue_entries": 0 if rev is None else rev["count"],
            "provider_cost_entries": 0 if cost is None else cost["count"],
            "payment_fee_entries": 0 if fee is None else fee["count"],
            "is_complete": not missing,
            "missing_evidence": missing,
        })
    return {"models": results, "model_count": len(results)}
