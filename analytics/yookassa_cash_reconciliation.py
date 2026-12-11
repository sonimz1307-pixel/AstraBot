"""Read-only reconciliation of recorded YooKassa receipts and cash refunds."""

from datetime import date
from decimal import Decimal, InvalidOperation

from analytics.payment_fee_import import reconcile_payment_fees, summarize_payment_fees

_ZERO = Decimal("0.00")


def reconcile_yookassa_cash(connection, *, payment_ids, expected_refunds=None,
                            fee_connection=None, expected_fee_ids=None):
    """Summarize cash for explicitly selected originating payments.

    To establish completeness, supply all successful (shop_id, refund_id)
    pairs for this payment selection from independently verified shop data.
    An empty collection confirms no successful refunds. None reports recorded
    refund evidence while leaving net receipts unavailable.

    An optional fee connection reads normalized imports from analytics staging.
    Supply the independently verified complete set of fee IDs to finalize the
    fee total. Net after fees requires both refunds and fees to be verified.
    """
    payments = _unique_identifiers(payment_ids, "payment IDs")
    expected = None if expected_refunds is None else _expected_refund_keys(expected_refunds)
    expected_fees = (None if expected_fee_ids is None
                     else _unique_identifiers(expected_fee_ids, "fee IDs"))
    if expected_fees is not None and fee_connection is None:
        raise ValueError("Expected fees require an analytics staging connection")

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT payment_id, amount_rub::numeric, state, provider_status,
                       metadata->>'yookassa_account', metadata->>'yookassa_shop_id'
                  FROM public.yookassa_payment_intents
                 WHERE payment_id = ANY(%s::text[])
                """,
                (list(payments),),
            )
            payment_rows = cursor.fetchall()
            cursor.execute(
                """
                SELECT payment_id, refund_id, shop_account, shop_id, amount, payment_amount, currency
                  FROM public.yookassa_refunds
                 WHERE payment_id = ANY(%s::text[]) AND status = 'succeeded'
                """,
                (list(payments),),
            )
            refund_rows = cursor.fetchall()

    payment_evidence = {}
    shops = {}
    for payment_id, amount, state, status, shop_account, shop_id in payment_rows:
        if payment_id in payment_evidence:
            raise ValueError("YooKassa payment evidence is ambiguous")
        if state != "applied" or status != "succeeded":
            raise ValueError("Cash reconciliation requires a confirmed YooKassa payment")
        if shop_account not in ("legacy", "new") or not _canonical_id(shop_id):
            raise ValueError("Confirmed payment requires the original YooKassa shop identity")
        _positive_rub(amount)
        shop = (shop_account, shop_id)
        payment_evidence[payment_id] = (shop, amount)
        summary = shops.setdefault(shop, dict(payment_count=0, succeeded_refund_count=0,
                                             gross_receipts_rub=_ZERO, recorded_cash_refunds_rub=_ZERO))
        summary["payment_count"] += 1
        summary["gross_receipts_rub"] += amount
    if payment_evidence.keys() != payments:
        raise ValueError("Confirmed YooKassa payment evidence is missing")

    refunded_by_payment = {}
    recorded = set()
    for payment_id, refund_id, shop_account, shop_id, amount, payment_amount, currency in refund_rows:
        shop = (shop_account, shop_id)
        original_shop, original_amount = payment_evidence[payment_id]
        if shop != original_shop or currency != "RUB" or payment_amount != original_amount:
            raise ValueError("Cash refund disagrees with the original payment shop, amount or currency")
        key = (shop_id, refund_id)
        if not _canonical_id(refund_id) or key in recorded:
            raise ValueError("Missing or duplicate YooKassa cash refund identity")
        _positive_rub(amount)
        refunded = refunded_by_payment.get(payment_id, _ZERO) + amount
        if refunded > original_amount:
            raise ValueError("Cash refunds exceed the original payment amount")
        recorded.add(key)
        refunded_by_payment[payment_id] = refunded
        shops[shop]["succeeded_refund_count"] += 1
        shops[shop]["recorded_cash_refunds_rub"] += amount

    if expected is not None and expected != recorded:
        raise ValueError("Recorded cash refunds do not match independently verified refund IDs")

    by_shop = [dict(shop_account=account, shop_id=shop_id, **_cash_totals(summary, expected is not None))
               for (account, shop_id), summary in sorted(shops.items())]
    totals = dict(payment_count=len(payments), succeeded_refund_count=len(recorded),
                  gross_receipts_rub=sum((row["gross_receipts_rub"] for row in by_shop), _ZERO),
                  recorded_cash_refunds_rub=sum(refunded_by_payment.values(), _ZERO))
    result = dict(**_cash_totals(totals, expected is not None), shops=by_shop)
    if fee_connection is not None:
        fees = _read_fee_entries(fee_connection, payments, expected_fees)
        _attach_fees(result, payment_evidence, fees, expected_fees)
    return result


def _read_fee_entries(connection, payments, expected_fees):
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT entry.source_entry_id, document.source_document, entry.payload
                  FROM nabex_analytics.financial_import_entries entry
                  JOIN nabex_analytics.financial_import_documents document USING (document_id)
                 WHERE document.source_kind = 'payment_fee'
                   AND (entry.payload->>'payment_id' = ANY(%s::text[])
                        OR entry.source_entry_id = ANY(%s::text[]))
                """,
                (list(payments), list(expected_fees or ())),
            )
            rows = cursor.fetchall()

    fees = []
    for fee_id, source_document, payload in rows:
        if (not isinstance(payload, dict) or not _canonical_id(fee_id)
                or not _canonical_id(payload.get("payment_id")) or payload.get("fee_id") != fee_id
                or payload.get("source_document") != source_document):
            raise ValueError("Imported payment fee does not match its stored identity")
        fee = dict(payload)
        rate_date = fee.get("rate_date")
        if rate_date is not None:
            try:
                fee["rate_date"] = date.fromisoformat(rate_date)
            except (TypeError, ValueError):
                raise ValueError("Imported payment fee requires a valid rate date") from None
        rate = fee.get("rate_to_rub")
        if fee.get("currency") == "RUB" and rate is not None:
            try:
                valid_rate = Decimal(str(rate)) == 1
            except InvalidOperation:
                valid_rate = False
            if not valid_rate:
                raise ValueError("RUB payment fees require a unit conversion rate")
        fees.append(fee)
    return fees


def _attach_fees(result, payments, fees, expected_fees):
    payment_rows = [dict(payment_id=payment_id, shop_account=shop[0], currency="RUB")
                    for payment_id, (shop, _) in payments.items()]
    reconciliation = reconcile_payment_fees(fees, payment_rows)
    if not reconciliation["is_reconciled"]:
        raise ValueError("Imported payment fees disagree with their originating payment, shop or currency")
    if expected_fees is not None and {fee["fee_id"] for fee in fees} != expected_fees:
        raise ValueError("Imported payment fees do not match independently verified fee IDs")

    fees_by_shop = {}
    for fee in fees:
        shop, _ = payments[fee["payment_id"]]
        fees_by_shop.setdefault(shop, []).append(fee)
    verified = expected_fees is not None
    missing = set(reconciliation["missing_payment_ids"])
    result["missing_fee_payment_count"] = len(missing)
    for shop_row in result["shops"]:
        shop = (shop_row["shop_account"], shop_row["shop_id"])
        missing_count = sum(payments[payment_id][0] == shop for payment_id in missing)
        shop_row["missing_fee_payment_count"] = missing_count
        _add_fee_totals(shop_row, fees_by_shop.get(shop, []), verified and not missing_count)
    _add_fee_totals(result, fees, verified and reconciliation["is_financially_complete"])


def _add_fee_totals(cash_row, fees, verified):
    totals = summarize_payment_fees(fees)
    recorded_fees = totals["total_rub"]
    final_fees = recorded_fees if verified else None
    net = cash_row["net_receipts_rub"]
    cash_row.update(payment_fee_count=totals["fee_count"], recorded_payment_fees_rub=recorded_fees,
                    payment_fees_rub=final_fees, fees_verified=verified and final_fees is not None,
                    net_after_payment_fees_rub=None if net is None or final_fees is None else net - final_fees)


def _cash_totals(summary, refunds_verified):
    cash_refunds = summary["recorded_cash_refunds_rub"] if refunds_verified else None
    net = summary["gross_receipts_rub"] - cash_refunds if refunds_verified else None
    return dict(**summary, cash_refunds_rub=cash_refunds, net_receipts_rub=net,
                refunds_verified=refunds_verified)


def _canonical_id(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _unique_identifiers(values, label):
    if not isinstance(values, (list, tuple)) or not all(_canonical_id(value) for value in values):
        raise ValueError(f"Expected a list of canonical {label}")
    unique = set(values)
    if len(unique) != len(values):
        raise ValueError(f"Duplicate {label}")
    return unique


def _expected_refund_keys(refunds):
    if not isinstance(refunds, (list, tuple)):
        raise ValueError("Expected refund IDs must be a list of shop and refund pairs")
    keys = set()
    for pair in refunds:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(_canonical_id(value) for value in pair)):
            raise ValueError("Expected refund IDs must be canonical shop and refund pairs")
        key = tuple(pair)
        if key in keys:
            raise ValueError("Duplicate expected YooKassa cash refund identity")
        keys.add(key)
    return keys


def _positive_rub(amount):
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0:
        raise ValueError("Confirmed YooKassa amounts must be positive finite RUB values")
