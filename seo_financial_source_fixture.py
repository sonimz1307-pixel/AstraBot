"""Synthetic adapter to existing PR #1 financial reconciliation.

No DB/provider calls. The existing analytics package must be supplied by
the caller's checkout; no copied financial rules or runtime integration.
Only fixture identifiers are allowed here. A reconciled selected batch
does not establish coverage of all real expenses.
"""
from decimal import Decimal
import re

from seo_conversion_offline import Expense, _utc


def _fixture(value):
    if not isinstance(value, str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,60}", value):
        raise ValueError("synthetic identifier required")
    return value


def _kopecks(value):
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("reconciled Decimal RUB amount required")
    scaled = value * 100
    if scaled != scaled.to_integral_value() or scaled > 2**53-1:
        raise ValueError("exact integer kopecks required")
    return int(scaled)


def generation_expenses(costs, jobs, charges, owners, *, account):
    """Reuse existing verification and FX conversion for a selected batch.

    owners is explicit synthetic generation-to-canonical-customer evidence.
    Unknown owners stay unassigned. None denotes unavailable reconciliation,
    distinct from a verified zero-row selected batch. Scope one account.
    """
    from analytics.provider_cost_import import reconcile_provider_costs
    from analytics.fx import sum_provider_costs_rub

    _fixture(account)
    if costs is None or jobs is None or charges is None or owners is None:
        return None
    for row in costs:
        _fixture(row["entry_id"])
        _fixture(row["generation_ref"])
        _fixture(row["source_document"])
    for row in jobs:
        _fixture(row["generation_ref"])
        _fixture(row["charge_ref"])
    for row in charges:
        _fixture(row["ref_id"])
    for ref, owner in owners.items():
        _fixture(ref)
        if owner is not None:
            _fixture(owner)
    result = reconcile_provider_costs(costs, jobs, charges)
    if not result["is_reconciled"]:
        return None
    converted = sum_provider_costs_rub(costs)
    if converted["total_rub"] is None or converted["total_rub"] != result["total_rub"]:
        return None
    amounts = {r["entry_id"]: r["amount_rub"] for r in converted["converted_entries"]}
    out = []
    for row in costs:
        amount = amounts[row["entry_id"]]
        if amount != row["amount_rub"]:
            return None
        kopecks = _kopecks(amount)
        at = _utc(row["incurred_at"])
        if kopecks:
            out.append(Expense("provider:" + account, row["entry_id"], "generation",
                               at, kopecks, "confirmed", customer=owners.get(row["generation_ref"])))
    return out


def payment_fee_expenses(fees, payments, orders, *, account, provider):
    """Use existing bank fee reconciliation; preserve each fee timestamp.

    orders maps synthetic processor payment IDs to canonical order IDs.
    provider is the same account-scoped provider key used in SEO payments.
    No tariff-based fee estimates or implied zero fees.
    """
    from analytics.payment_fee_import import reconcile_payment_fees, summarize_payment_fees

    _fixture(account)
    if provider != "tbank:" + account:
        raise ValueError("account-scoped synthetic provider required")
    if fees is None or payments is None or orders is None:
        return None
    for row in payments:
        _fixture(row["payment_id"])
        if row["shop_account"] != account:
            raise ValueError("mixed fixture merchant account")
    for row in fees:
        _fixture(row["fee_id"])
        _fixture(row["payment_id"])
        _fixture(row["source_document"])
        if row["shop_account"] != account:
            raise ValueError("mixed fixture merchant account")
    for payment_id, order_id in orders.items():
        _fixture(payment_id)
        _fixture(order_id)
    if set(orders) != {r["payment_id"] for r in payments} or len(set(orders.values())) != len(orders):
        return None
    result = reconcile_payment_fees(fees, payments)
    if not result["is_financially_complete"]:
        return None
    expected = {r["payment_id"]: r["fee_amount_rub"] for r in result["by_payment"]}
    actual = {k: Decimal("0") for k in expected}
    out = []
    for row in fees:
        amount = summarize_payment_fees([row])["total_rub"]
        if amount is None or amount != row["amount_rub"]:
            return None
        kopecks = _kopecks(amount)
        at = _utc(row["charged_at"])
        actual[row["payment_id"]] += amount
        if kopecks:
            out.append(Expense("fee:" + account, row["fee_id"], "payment_fee",
                               at, kopecks, "confirmed", provider=provider,
                               order=orders[row["payment_id"]]))
    return out if actual == expected else None


def tbank_payments(rows, *, account):
    """Reconcile synthetic sale/credit tuples using the pinned analytics verifier.

    Rows are (fixture_order, fixture_customer_or_None, applied_at, evidence).
    Evidence is a 17-column synthetic SQL result tuple. No real connection.
    """
    from analytics.tbank_receipts import _verified_tbank_orders, _receipt_totals
    from seo_conversion_offline import Payment
    from uuid import UUID

    _fixture(account)
    if rows is None:
        return None
    evidence_rows, ids, metadata = [], [], {}
    bank_ids, ledger_ids = set(), set()
    for order, customer, applied_at, evidence in rows:
        _fixture(order)
        if customer is not None:
            _fixture(customer)
        at = _utc(applied_at)
        if len(evidence) != 17:
            raise ValueError("invalid synthetic evidence")
        e = tuple(evidence)
        for i in (0, 3, 7, 8, 12, 13, 15):
            _fixture(e[i])
        if e[0] != order or e[2] != at or e[7] in bank_ids or e[15] in ledger_ids:
            return None
        if type(e[6]) is not int or not 0 < e[6] <= 2**53-1:
            return None
        if customer is not None and customer != e[3]:
            return None
        bank_ids.add(e[7])
        ledger_ids.add(e[15])
        uid = str(UUID(int=len(ids)+1))
        ids.append(uid)
        metadata[uid] = (order, customer, at)
        evidence_rows.append((uid, *e[1:12], uid if e[12] == order else e[12], *e[13:]))

    if len({v[0] for v in metadata.values()}) != len(ids):
        return None

    class SyntheticCursor:
        def execute(self, query, params):
            if set(params[0]) != set(ids):
                raise ValueError("unexpected fixture query")
        def fetchall(self):
            return evidence_rows

    try:
        verified = _verified_tbank_orders(SyntheticCursor(), ids)
    except ValueError:
        return None
    result = [Payment("tbank:" + account, metadata[k][0], metadata[k][1],
                      metadata[k][2], v["amount_kopecks"], "applied")
              for k, v in verified.items()]
    if _receipt_totals(verified)["gross_receipts_rub"] != Decimal(sum(p.kopecks for p in result)).scaleb(-2):
        return None
    return result


def tbank_refunds(receipt_rows, entries, expected_ids, *, account):
    """Selected synthetic finalized cash refunds, with explicit effective times.

    No live coverage claim. Missing expected IDs or timestamps fail closed.
    """
    from analytics.tbank_cash_reconciliation import _reconcile_outflows
    from seo_conversion_offline import Refund
    from uuid import UUID

    _fixture(account)
    if receipt_rows is None or entries is None or expected_ids is None:
        return None
    payments = tbank_payments(receipt_rows, account=account)
    if payments is None:
        return None
    orders, mapping = {}, {}
    for i, (order, _, _, evidence) in enumerate(receipt_rows, 1):
        uid = str(UUID(int=i))
        mapping[order] = uid
        orders[uid] = {"bank_payment_id": evidence[7], "amount_kopecks": evidence[6]}
    for key in expected_ids:
        _fixture(key)
    normalized, out = [], []
    for entry in entries:
        for key in ("entry_id", "order_id", "bank_payment_id", "source_ref"):
            _fixture(entry[key])
        if entry.get("state") != "confirmed" or entry.get("kind") != "cash_refund":
            return None
        if entry["order_id"] not in mapping or entry.get("effective_at") is None:
            return None
        at = _utc(entry["effective_at"])
        payment = next(p for p in payments if p.order == entry["order_id"])
        if at < payment.at:
            return None
        normalized.append({**entry, "order_id": mapping[entry["order_id"]]})
        out.append(Refund("tbank:" + account, entry["entry_id"], entry["order_id"],
                          at, entry["amount_kopecks"], "confirmed"))
    try:
        totals, complete = _reconcile_outflows(normalized, expected_ids, orders, kind="refund")
    except ValueError:
        return None
    if not complete or sum(totals.values()) != sum(r.kopecks for r in out):
        return None
    return out
