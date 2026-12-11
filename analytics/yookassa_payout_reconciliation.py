"""Match confirmed bank postings to independently itemized YooKassa payouts."""

from decimal import Decimal, InvalidOperation

from analytics.calendar_cash_statement import _canonical_ref, _moscow_posted_day
from analytics.yookassa_registry import _operation_events


def reconcile_yookassa_payouts(registries, *, payout_allocations, bank_postings):
    """Produce dated cash entries for a fully matched selection of operations.

    Parse registries first. Each allocation supplies a shop ID, payout ID,
    source reference and lists of payment and refund IDs from verified payout
    detail. Each matching bank posting supplies the same shop and payout IDs,
    a globally namespaced bank entry ID, source reference, signed RUB amount,
    and posting day or timestamp. The caller separately verifies period coverage.
    """
    operations, grouped = _index_registry_operations(registries)
    allocations = _index_payouts(payout_allocations, "Payout allocations")
    bank = _index_payouts(bank_postings, "Bank postings")
    if allocations.keys() != bank.keys():
        raise ValueError("Bank postings do not match the verified payout IDs and shops")

    used_operations = set()
    used_bank_ids = set()
    for (shop_id, payout_id), allocation in allocations.items():
        posting = bank[shop_id, payout_id]
        bank_id = posting.get("bank_entry_id")
        if not _canonical_ref(bank_id) or bank_id in used_bank_ids:
            raise ValueError("Missing or duplicate bank entry ID")
        used_bank_ids.add(bank_id)
        posted_day = _moscow_posted_day(posting)
        transfers = []
        for kind in ("payments", "refunds"):
            field = "payment_ids" if kind == "payments" else "refund_ids"
            ids = allocation.get(field, ())
            if not isinstance(ids, (list, tuple)) or not all(_canonical_ref(value) for value in ids):
                raise ValueError("Payout membership requires lists of operation IDs")
            for operation_id in ids:
                key = (shop_id, kind, operation_id)
                if key not in operations or key in used_operations:
                    raise ValueError("Payout operation is missing, from another shop, or assigned more than once")
                row = operations[key]
                if posted_day < _moscow_posted_day({"posted_at": row.get("operation_at")}):
                    raise ValueError("Bank posting predates the registry operation")
                used_operations.add(key)
                transfers.extend(_operation_events(shop_id, kind, row))
        if not transfers:
            raise ValueError("Payout allocation contains no operations")
        net = sum((amount if category == "receipts" else -amount
                   for _, category, amount in transfers), Decimal("0.00"))
        if _signed_rub(posting.get("amount_rub")) != net:
            raise ValueError("Bank posting amount disagrees with payments, refunds and withholdings")

        for event_id, category, amount in transfers:
            grouped[category].append(dict(
                event_id=event_id, amount_rub=amount, posted_date_msk=posted_day.isoformat(),
                source_ref=posting["source_ref"], bank_entry_id=bank_id, payout_id=payout_id,
                payout_source_ref=allocation["source_ref"],
            ))

    if used_operations != operations.keys():
        raise ValueError("Verified payouts do not cover every selected registry operation")
    return dict(payout_count=len(bank), entries_by_category=grouped)


def _index_registry_operations(registries):
    if not isinstance(registries, (list, tuple)):
        raise ValueError("YooKassa registries must be a list or tuple")
    indexed, grouped = {}, {}
    for registry in registries:
        kind = registry.get("kind") if isinstance(registry, dict) else None
        if kind not in ("payments", "refunds") or not _canonical_ref(registry.get("shop_id")):
            raise ValueError("Each parsed registry requires a shop and operation kind")
        categories = ("receipts", "payment_fees") if kind == "payments" else ("cash_refunds",)
        for category in categories:
            grouped.setdefault(category, [])
        for row in registry["operations"]:
            key = (registry["shop_id"], kind, row["operation_id"])
            if key in indexed:
                raise ValueError("Duplicate operation across YooKassa registries")
            indexed[key] = row
    return indexed, grouped


def _index_payouts(rows, label):
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f"{label} must be a list or tuple")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not all(
            _canonical_ref(row.get(field)) for field in ("shop_id", "payout_id", "source_ref")
        ):
            raise ValueError(f"{label} require a shop ID, payout ID and source reference")
        key = (row["shop_id"], row["payout_id"])
        if key in indexed:
            raise ValueError(f"{label} contain a duplicate payout ID for the same shop")
        indexed[key] = row
    return indexed


def _signed_rub(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Bank posting requires a finite signed RUB amount") from None
    if not amount.is_finite() or amount == 0:
        raise ValueError("Bank posting requires a finite nonzero signed RUB amount")
    return amount
