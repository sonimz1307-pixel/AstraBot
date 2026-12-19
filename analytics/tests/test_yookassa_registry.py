import unittest
from contextlib import nullcontext
from decimal import Decimal

from analytics.calendar_cash_statement import calendar_cash_statement
from analytics.yookassa_registry import build_yookassa_settlement_entries, parse_yookassa_registry

def _cash_source(entries, source_ref):
    rows = list(entries)
    return dict(
        source_ref=source_ref, coverage_start="2026-03-01", coverage_end="2026-05-01",
        entries=rows, control_entry_count=len(rows),
        control_total_rub=sum((row["amount_rub"] for row in rows), Decimal("0.00")),
    )


_PAYMENTS = """РЕЕСТР ПЛАТЕЖЕЙ ПО ДОГОВОРУ ТЕСТ.1 (123456)
Дата платежей: 2026-03-31

Идентификатор платежа;Сумма платежа;Валюта платежа;Сумма за вычетом комиссии и НДС;Время платежа;Описание
payment-a;100.00;RUB;97,50;31.03.2026 23:55:00;"Тест; касса"

Сумма принятых платежей типа AC: 100.00 RUB
Сумма принятых платежей: 100.00 RUB
Сумма принятых платежей за вычетом комиссии и НДС: 97.50 RUB
Число платежей: 1
По договору ТЕСТ.1
"""
_REFUNDS = """РЕЕСТР ВОЗВРАТОВ ПО ДОГОВОРУ ТЕСТ.1 (123456)
Дата возвратов: 2026-04-02

Идентификатор возврата;Идентификатор платежа;Сумма возврата;Валюта возврата;Время возврата
refund-a;payment-a;25.00;RUB;31.03.2026 23:59:00

Сумма возвратов: 25.00 RUB
Число возвратов: 1
По договору ТЕСТ.1
"""


class _ReadOnlyCursor:
    def __init__(self, result_sets):
        self.result_sets = iter(result_sets)
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, *_args):
        if str(query).lstrip().upper().startswith("SELECT"):
            self.rows = next(self.result_sets)

    def fetchall(self):
        return self.rows


class _ReadOnlyConnection:
    def __init__(self, result_sets):
        self.result_sets = result_sets

    def transaction(self):
        return nullcontext()

    def cursor(self):
        return _ReadOnlyCursor(self.result_sets)


class YooKassaRegistryTests(unittest.TestCase):
    def test_matching_caller_refund_ids_remain_untrusted_and_net_receipts_unknown(self):
        from analytics.yookassa_cash_reconciliation import reconcile_yookassa_cash
        connection = _ReadOnlyConnection([
            [("payment-1", Decimal("100.00"), "applied", "succeeded", "legacy", "shop-1")],
            [("payment-1", "refund-1", "legacy", "shop-1",
              Decimal("20.00"), Decimal("100.00"), "RUB")],
        ])
        result = reconcile_yookassa_cash(
            connection, payment_ids=["payment-1"],
            expected_refunds=[("shop-1", "refund-1")],
        )
        self.assertTrue(result["refund_ids_match"])
        self.assertFalse(result["refund_scope_authenticity_verified"])
        self.assertEqual(result["refund_verification_status"],
                         "expected_ids_match_untrusted_scope")
        self.assertEqual(result["recorded_cash_refunds_rub"], Decimal("20.00"))
        self.assertIsNone(result["cash_refunds_rub"])
        self.assertIsNone(result["net_receipts_rub"])
        self.assertFalse(result["refunds_verified"])

    def test_refund_id_agreement_alone_does_not_authenticate_cash_completeness(self):
        from analytics.yookassa_cash_reconciliation import _cash_totals
        totals = dict(
            payment_count=1, succeeded_refund_count=0,
            gross_receipts_rub=Decimal("100.00"),
            recorded_cash_refunds_rub=Decimal("0.00"),
        )
        result = _cash_totals(totals, False)
        self.assertIsNone(result["cash_refunds_rub"])
        self.assertIsNone(result["net_receipts_rub"])
        self.assertFalse(result["refunds_verified"])


    def test_payments_and_refunds_keep_operation_dates_separate_from_postings(self):
        payments = parse_yookassa_registry("\ufeff" + _PAYMENTS, shop_id="123456", kind="payments")
        refunds = parse_yookassa_registry(_REFUNDS, shop_id="123456", kind="refunds")
        self.assertEqual(payments["operations"][0]["withheld_rub"], Decimal("2.50"))
        self.assertEqual(refunds["operations"][0]["payment_id"], "payment-a")
        self.assertEqual(refunds["operations"][0]["operation_at"].day, 31)
        self.assertEqual(refunds["report_period"], "2026-04-02")

        sale_entries = build_yookassa_settlement_entries(payments, {
            "yookassa:123456:payment:payment-a": dict(amount_rub="100", posted_date_msk="2026-04-01", source_ref="bank:1"),
            "yookassa:123456:withheld:payment-a": dict(amount_rub="2.50", posted_date_msk="2026-04-01", source_ref="bank:1"),
        })
        refund_entries = build_yookassa_settlement_entries(refunds, {
            "yookassa:123456:refund:refund-a": dict(amount_rub="25", posted_date_msk="2026-04-03", source_ref="bank:2"),
        })
        self.assertNotIn("cash_refunds", sale_entries)
        self.assertEqual(refund_entries["cash_refunds"][0]["posted_date_msk"], "2026-04-03")
        sources = {category: _cash_source(entries, "bank:matched")
                   for category, entries in {**sale_entries, **refund_entries}.items()}
        march = calendar_cash_statement(start="2026-03-01", end="2026-04-01", sources=sources)
        april = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources=sources)
        self.assertEqual(march["receipts"], Decimal("0.00"))
        self.assertEqual(april["net_receipts"], Decimal("75.00"))
        self.assertEqual(april["payment_fees"], Decimal("2.50"))

    def test_mismatched_store_totals_duplicate_rows_and_missing_dates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not match the requested kind and shop"):
            parse_yookassa_registry(_PAYMENTS, shop_id="678901", kind="payments")
        bad_total = _PAYMENTS.replace("Число платежей: 1", "Число платежей: 2")
        with self.assertRaisesRegex(ValueError, "totals disagree"):
            parse_yookassa_registry(bad_total, shop_id="123456", kind="payments")
        bad_net = _PAYMENTS.replace("97.50 RUB", "99.50 RUB")
        with self.assertRaisesRegex(ValueError, "net total disagrees"):
            parse_yookassa_registry(bad_net, shop_id="123456", kind="payments")
        row = next(line for line in _PAYMENTS.splitlines() if line.startswith("payment-a;"))
        with self.assertRaisesRegex(ValueError, "identifiers are missing or duplicated"):
            parse_yookassa_registry(_PAYMENTS.replace(row, f"{row}\n{row}"), shop_id="123456", kind="payments")

        refunds = parse_yookassa_registry(_REFUNDS, shop_id="123456", kind="refunds")
        with self.assertRaisesRegex(ValueError, "does not cover"):
            build_yookassa_settlement_entries(refunds, {})
        with self.assertRaisesRegex(ValueError, "amount does not match"):
            build_yookassa_settlement_entries(refunds, {
                "yookassa:123456:refund:refund-a": dict(amount_rub="26", posted_date_msk="2026-04-03", source_ref="bank:2"),
            })
        with self.assertRaisesRegex(ValueError, "timezone-aware posting timestamp"):
            build_yookassa_settlement_entries(refunds, {
                "yookassa:123456:refund:refund-a": dict(amount_rub="25", source_ref="bank:2"),
            })
