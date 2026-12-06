import unittest
from datetime import datetime, timezone
from decimal import Decimal

from analytics.token_revenue_attribution import attribute_paid_token_revenue


class TokenRevenueAttributionTests(unittest.TestCase):
    def setUp(self):
        self.t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.t1 = datetime(2026, 12, 2, tzinfo=timezone.utc)
        self.t2 = datetime(2026, 12, 3, tzinfo=timezone.utc)

    def test_fifo_paid_receipts_are_attributed_to_actual_model_debits(self):
        result = attribute_paid_token_revenue(
            paid_topups=[
                {"user_id": 1, "payment_id": "p1", "tokens": 100, "amount_rub": "200",
                 "credited_at": self.t0},
                {"user_id": 1, "payment_id": "p2", "tokens": 100, "amount_rub": "300",
                 "credited_at": self.t1},
            ],
            token_debits=[
                {"user_id": 1, "charge_id": "c1", "tokens": 60, "model": "Seedance 2.5",
                 "charged_at": self.t1},
                {"user_id": 1, "charge_id": "c2", "tokens": 80, "model": "Kling",
                 "charged_at": self.t2},
            ],
        )
        models = {row["model"]: row for row in result["models"]}
        self.assertEqual(models["Seedance 2.5"]["attributed_revenue_rub"], Decimal("120"))
        self.assertEqual(models["Kling"]["attributed_revenue_rub"], Decimal("200"))
        self.assertEqual(result["unattributed_tokens"], 0)
        self.assertEqual(result["unconsumed_paid_tokens"], 60)
        self.assertFalse(result["cash_refunds_included"])

    def test_unknown_free_or_opening_balance_tokens_are_not_invented_as_revenue(self):
        result = attribute_paid_token_revenue(
            paid_topups=[],
            token_debits=[{"user_id": 1, "charge_id": "c1", "tokens": 25, "model": "Suno",
                           "charged_at": self.t1}],
        )
        self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("0"))
        self.assertEqual(result["models"][0]["unattributed_tokens"], 25)
        self.assertEqual(result["unattributed_tokens"], 25)

    def test_partial_paid_lot_consumption_is_split_exactly(self):
        result = attribute_paid_token_revenue(
            paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 3, "amount_rub": "10",
                          "credited_at": self.t0}],
            token_debits=[{"user_id": 1, "charge_id": "c1", "tokens": 1, "model": "Image",
                           "charged_at": self.t1},
                          {"user_id": 1, "charge_id": "c2", "tokens": 1, "model": "Video",
                           "charged_at": self.t2}],
        )
        amounts = {row["model"]: row["attributed_revenue_rub"] for row in result["models"]}
        self.assertEqual(amounts["Image"], Decimal("10") / Decimal("3"))
        self.assertEqual(amounts["Video"], Decimal("10") / Decimal("3"))
        self.assertEqual(result["unconsumed_paid_tokens"], 1)

    def test_duplicate_payment_and_charge_ids_are_rejected(self):
        topup = {"user_id": 1, "payment_id": "p1", "tokens": 10, "amount_rub": "20",
                 "credited_at": self.t0}
        with self.assertRaisesRegex(ValueError, "duplicate payment_id"):
            attribute_paid_token_revenue(paid_topups=[topup, topup], token_debits=[])
        debit = {"user_id": 1, "charge_id": "c1", "tokens": 1, "model": "Kling",
                 "charged_at": self.t1}
        with self.assertRaisesRegex(ValueError, "duplicate charge_id"):
            attribute_paid_token_revenue(paid_topups=[], token_debits=[debit, debit])

    def test_invalid_money_counts_and_naive_timestamps_are_rejected(self):
        for amount in ("NaN", "Infinity", "-1", "bad", "0"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    attribute_paid_token_revenue(
                        paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 1,
                                      "amount_rub": amount, "credited_at": self.t0}],
                        token_debits=[],
                    )
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            attribute_paid_token_revenue(
                paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 1, "amount_rub": "1",
                              "credited_at": datetime(2026, 12, 1)}],
                token_debits=[],
            )

    def test_same_timestamp_topup_is_available_before_debit(self):
        result = attribute_paid_token_revenue(
            paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 10, "amount_rub": "50",
                          "credited_at": self.t1}],
            token_debits=[{"user_id": 1, "charge_id": "c1", "tokens": 5, "model": "Kling",
                           "charged_at": self.t1}],
        )
        self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("25"))


if __name__ == "__main__":
    unittest.main()
