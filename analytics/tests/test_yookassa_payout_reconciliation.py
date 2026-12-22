import unittest
from decimal import Decimal

from analytics.calendar_cash_statement import calendar_cash_statement
from analytics.yookassa_payout_reconciliation import reconcile_yookassa_payouts
from analytics.yookassa_registry import parse_yookassa_registry

_SALE = """РЕЕСТР ПЛАТЕЖЕЙ ПО ДОГОВОРУ ТЕСТ.2 (123456)
Дата платежей: 2026-03-31
Идентификатор платежа;Сумма платежа;Валюта платежа;Сумма за вычетом комиссии и НДС;Время платежа
payment-a;100.00;RUB;97.50;31.03.2026 22:00:00
payment-b;50.00;RUB;49.50;31.03.2026 22:05:00
Сумма принятых платежей: 150.00 RUB
Сумма принятых платежей за вычетом комиссии и НДС: 147.00 RUB
Число платежей: 2
"""
def _cash_source(entries):
    rows = list(entries)
    return dict(
        source_ref="verified-test-coverage", coverage_start="2026-03-01", coverage_end="2026-05-01",
        entries=rows, control_entry_count=len(rows),
        control_total_rub=sum((row["amount_rub"] for row in rows), Decimal("0.00")),
    )


_REFUND = """РЕЕСТР ВОЗВРАТОВ ПО ДОГОВОРУ ТЕСТ.2 (123456)
Дата возвратов: 2026-03-31
Идентификатор возврата;Идентификатор платежа;Сумма возврата;Валюта возврата;Время возврата
refund-a;older-payment;25.00;RUB;31.03.2026 22:10:00
Сумма возвратов: 25.00 RUB
Число возвратов: 1
"""


class YooKassaPayoutReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.payments = parse_yookassa_registry(_SALE, shop_id="123456", kind="payments")
        self.refunds = parse_yookassa_registry(_REFUND, shop_id="123456", kind="refunds")
        self.allocation = dict(shop_id="123456", payout_id="payout-1", source_ref="provider-detail-1",
                               payment_ids=["payment-a", "payment-b"], refund_ids=["refund-a"])
        self.bank = dict(shop_id="123456", payout_id="payout-1", source_ref="bank-statement-1",
                         bank_entry_id="bank:entry:1", amount_rub="122.00", posted_at="2026-03-31T21:15:00Z")

    def test_batch_net_matches_bank_and_applies_posting_date_to_all_operations(self):
        result = reconcile_yookassa_payouts([self.payments, self.refunds],
                                            payout_allocations=[self.allocation], bank_postings=[self.bank])
        self.assertEqual(result["payout_count"], 1)
        grouped = result["entries_by_category"]
        self.assertEqual(len(grouped["receipts"]), 2)
        entries = [entry for group in grouped.values() for entry in group]
        self.assertEqual({entry["posted_date_msk"] for entry in entries}, {"2026-04-01"})
        self.assertEqual({entry["bank_entry_id"] for entry in entries}, {"bank:entry:1"})
        sources = {category: _cash_source(entries) for category, entries in grouped.items()}
        march = calendar_cash_statement(start="2026-03-01", end="2026-04-01", sources=sources)
        april = calendar_cash_statement(start="2026-04-01", end="2026-05-01", sources=sources)
        self.assertEqual(march["receipts"], Decimal("0.00"))
        self.assertEqual(april["receipts"], Decimal("150.00"))
        self.assertEqual(april["cash_refunds"], Decimal("25.00"))
        self.assertEqual(april["payment_fees"], Decimal("3.00"))

    def test_separate_refund_matches_a_signed_bank_debit(self):
        result = reconcile_yookassa_payouts(
            [self.refunds], payout_allocations=[{**self.allocation, "payment_ids": []}],
            bank_postings=[{**self.bank, "amount_rub": "-25.00"}],
        )
        self.assertEqual(set(result["entries_by_category"]), {"cash_refunds"})
        self.assertEqual(result["entries_by_category"]["cash_refunds"][0]["amount_rub"], Decimal("25.00"))

    def test_wrong_amount_wrong_shop_and_incomplete_membership_are_rejected(self):
        cases = (
            (self.allocation, {**self.bank, "amount_rub": "122.01"}, "amount disagrees"),
            (self.allocation, {**self.bank, "shop_id": "654321"}, "verified payout IDs and shops"),
            ({**self.allocation, "refund_ids": []}, {**self.bank, "amount_rub": "147.00"}, "cover every"),
            ({**self.allocation, "payment_ids": ["payment-a", "payment-a"]}, self.bank, "assigned more than once"),
            (self.allocation, {**self.bank, "posted_at": "2026-03-30T12:00:00Z"}, "predates"),
        )
        for allocation, bank, error in cases:
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    reconcile_yookassa_payouts([self.payments, self.refunds],
                                                payout_allocations=[allocation], bank_postings=[bank])

    def test_bank_line_reuse_across_distinct_payouts_is_rejected(self):
        allocations = [
            {**self.allocation, "payment_ids": ["payment-a"], "refund_ids": []},
            {**self.allocation, "payout_id": "payout-2", "payment_ids": ["payment-b"], "refund_ids": []},
        ]
        bank = [{**self.bank, "amount_rub": "97.50"}, {**self.bank, "payout_id": "payout-2", "amount_rub": "49.50"}]
        with self.assertRaisesRegex(ValueError, "duplicate bank entry ID"):
            reconcile_yookassa_payouts([self.payments], payout_allocations=allocations, bank_postings=bank)
