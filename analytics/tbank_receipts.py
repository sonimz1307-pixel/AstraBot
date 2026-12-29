"""Read-only reconciliation of selected T-Bank gross receipts."""

from decimal import Decimal, InvalidOperation
from uuid import UUID


def reconcile_tbank_receipts(connection, *, order_ids):
    """Verify applied orders and their token credits from one source snapshot."""
    return _receipt_totals(_read_verified_tbank_orders(connection, order_ids))


def _canonical_order_id(order_id):
    if not isinstance(order_id, str):
        raise ValueError("Invalid T-Bank order ID")
    raw_id = order_id.removeprefix("nbx-") if order_id.startswith("nbx-") else order_id.removeprefix("tb-")
    try:
        value = UUID(raw_id)
    except ValueError:
        raise ValueError("Invalid T-Bank order ID") from None
    expected = value.hex if order_id.startswith("nbx-") else str(value)
    if raw_id != expected:
        raise ValueError("Invalid T-Bank order ID")
    return str(value)


def _read_verified_tbank_orders(connection, order_ids):
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            return _verified_tbank_orders(cursor, order_ids)


def _verified_tbank_orders(cursor, order_ids):
    """Match applied orders and their token credits in the caller's snapshot."""
    if not isinstance(order_ids, (list, tuple)) or not order_ids:
        raise ValueError("T-Bank order IDs must be a nonempty list or tuple")
    orders = set()
    for order_id in order_ids:
        canonical_id = _canonical_order_id(order_id)
        if canonical_id in orders:
            raise ValueError("Invalid or duplicate T-Bank order ID")
        orders.add(canonical_id)

    cursor.execute(
        """
        SELECT sale.id::text, sale.state, sale.applied_at, sale.user_id, sale.tokens,
               sale.plan_code, sale.amount_kopecks, sale.bank_payment_id,
               ledger.telegram_user_id, ledger.delta_tokens, ledger.reason,
               ledger.meta->>'provider', ledger.meta->>'order_id',
               ledger.meta->>'payment_id', ledger.meta->>'amount_rub',
               ledger.id::text, ledger.created_at
          FROM public.nabex_tbank_orders sale
          LEFT JOIN public.bot_balance_ledger ledger ON ledger.ref_id::text = sale.id::text
         WHERE sale.id = ANY(%s::uuid[])
        """,
        (list(orders),),
    )
    rows = cursor.fetchall()

    verified = {}
    for (order_id, state, applied_at, user_id, tokens, plan_code, amount_kopecks, bank_payment_id,
         credit_user, credit_tokens, reason, provider, metadata_order, metadata_payment, metadata_rub,
         ledger_id, credited_at) in rows:
        if order_id in verified:
            raise ValueError("T-Bank order has ambiguous token credits")
        if state != "applied" or applied_at is None:
            raise ValueError("T-Bank receipt requires an applied order")
        amount_rub = Decimal(amount_kopecks).scaleb(-2)
        expected_reason = "tbank_topup" if plan_code is None else "tbank_subscription"
        try:
            credited_amount_rub = Decimal(metadata_rub)
        except (InvalidOperation, TypeError):
            raise ValueError("T-Bank order and token credit evidence disagree") from None
        if ((credit_user, credit_tokens, reason, provider, metadata_order, metadata_payment)
                != (user_id, tokens, expected_reason, "tbank", order_id, bank_payment_id)
                or not credited_amount_rub.is_finite() or credited_amount_rub != amount_rub):
            raise ValueError("T-Bank order and token credit evidence disagree")
        verified[order_id] = dict(bank_payment_id=bank_payment_id, amount_kopecks=amount_kopecks,
                                  is_subscription=plan_code is not None, user_id=user_id, tokens=tokens,
                                  ledger_id=ledger_id, credited_at=credited_at)
    if verified.keys() != orders:
        raise ValueError("T-Bank order evidence is missing")
    return verified


def _receipt_totals(orders):
    subscription_count = sum(order["is_subscription"] for order in orders.values())
    return {
        "payment_count": len(orders),
        "topup_count": len(orders) - subscription_count,
        "subscription_count": subscription_count,
        "gross_receipts_rub": Decimal(sum(order["amount_kopecks"] for order in orders.values())).scaleb(-2),
    }
