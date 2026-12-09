"""Read-only reconciliation of selected T-Bank gross receipts."""

from decimal import Decimal, InvalidOperation
from uuid import UUID


def reconcile_tbank_receipts(connection, *, order_ids):
    """Verify applied orders and their token credits from one source snapshot."""
    if not isinstance(order_ids, (list, tuple)):
        raise ValueError("T-Bank order IDs must be a list or tuple")
    orders = set()
    for order_id in order_ids:
        if not isinstance(order_id, str):
            raise ValueError("Invalid T-Bank order ID")
        raw_id = order_id.removeprefix("tb-")
        try:
            canonical_id = str(UUID(raw_id))
        except ValueError:
            raise ValueError("Invalid T-Bank order ID") from None
        if canonical_id != raw_id or canonical_id in orders:
            raise ValueError("Invalid or duplicate T-Bank order ID")
        orders.add(canonical_id)

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT sale.id::text, sale.state, sale.applied_at, sale.user_id, sale.tokens,
                       sale.plan_code, sale.amount_kopecks, sale.bank_payment_id,
                       ledger.telegram_user_id, ledger.delta_tokens, ledger.reason,
                       ledger.meta->>'provider', ledger.meta->>'order_id',
                       ledger.meta->>'payment_id', ledger.meta->>'amount_rub'
                  FROM public.nabex_tbank_orders sale
                  LEFT JOIN public.bot_balance_ledger ledger ON ledger.ref_id::text = sale.id::text
                 WHERE sale.id = ANY(%s::uuid[])
                """,
                (list(orders),),
            )
            rows = cursor.fetchall()

    seen = set()
    topup_count = subscription_count = 0
    gross_receipts = Decimal("0.00")
    for (order_id, state, applied_at, user_id, tokens, plan_code, amount_kopecks, bank_payment_id,
         credit_user, credit_tokens, reason, provider, metadata_order, metadata_payment, metadata_rub) in rows:
        if order_id in seen:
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
        seen.add(order_id)
        gross_receipts += amount_rub
        if plan_code is None:
            topup_count += 1
        else:
            subscription_count += 1
    if seen != orders:
        raise ValueError("T-Bank order evidence is missing")
    return {
        "payment_count": len(seen),
        "topup_count": topup_count,
        "subscription_count": subscription_count,
        "gross_receipts_rub": gross_receipts,
    }
