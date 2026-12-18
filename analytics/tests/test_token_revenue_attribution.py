import unittest
from datetime import datetime, timedelta, timezone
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

    def test_returned_lots_hold_their_value_and_original_fifo_position(self):
        refund_time = self.t2 + timedelta(hours=1)
        result = attribute_paid_token_revenue(
            paid_topups=[
                {"user_id": 1, "payment_id": "old", "tokens": 6,
                 "amount_rub": "12", "credited_at": self.t0},
                {"user_id": 1, "payment_id": "new", "tokens": 10,
                 "amount_rub": "50", "credited_at": self.t1},
            ],
            token_debits=[
                {"user_id": 1, "charge_id": "held", "tokens": 8,
                 "model": "Seedance", "charged_at": self.t1},
                {"user_id": 1, "charge_id": "during", "tokens": 3,
                 "model": "Suno", "charged_at": self.t2},
                {"user_id": 1, "charge_id": "after", "tokens": 7,
                 "model": "Kling", "charged_at": refund_time + timedelta(hours=1)},
            ],
            token_refunds=[{"user_id": 1, "charge_id": "held", "tokens": 8,
                            "refunded_at": refund_time}],
        )
        self.assertEqual(
            [(row["charge_id"], row["payment_id"], row["tokens"]) for row in result["allocations"]],
            [("during", "new", 3), ("after", "old", 6), ("after", "new", 1)],
        )
        amounts = {row["model"]: row["attributed_revenue_rub"] for row in result["models"]}
        self.assertEqual(amounts, {"Suno": Decimal("15"), "Kling": Decimal("17")})
        self.assertEqual(result["unconsumed_paid_tokens"], 6)
        self.assertEqual(result["unattributed_tokens"], 0)

    def test_full_refund_only_restores_the_known_paid_portion(self):
        result = attribute_paid_token_revenue(
            paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 2,
                          "amount_rub": "12", "credited_at": self.t0}],
            token_debits=[{"user_id": 1, "charge_id": "mixed", "tokens": 5,
                           "model": "Kling", "charged_at": self.t1}],
            token_refunds=[{"user_id": 1, "charge_id": "mixed", "tokens": 5,
                            "refunded_at": self.t2}],
        )
        self.assertEqual(result["unconsumed_paid_tokens"], 2)
        self.assertEqual(result["unattributed_tokens"], 0)
        self.assertEqual(result["allocations"], [])
        self.assertEqual(result["models"], [])

    def test_partial_duplicate_unordered_and_wrong_owner_refunds_are_rejected(self):
        debit = {"user_id": 1, "charge_id": "c1", "tokens": 4, "model": "Kling",
                 "charged_at": self.t1}
        following_debit = {**debit, "charge_id": "c2", "charged_at": self.t2 + timedelta(hours=1)}
        refund = {"user_id": 1, "charge_id": "c1", "tokens": 4, "refunded_at": self.t2}
        cases = [
            ([{**refund, "tokens": 2}], "owner and quantity"),
            ([{**refund, "user_id": 2}], "owner and quantity"),
            ([{**refund, "charge_id": "unknown"}], "known charge_id"),
            ([refund, refund], "Duplicate token refund"),
            ([{**refund, "refunded_at": self.t0}], "order is ambiguous or precedes"),
            ([{**refund, "refunded_at": following_debit["charged_at"]}], "order is ambiguous"),
        ]
        for refunds, error in cases:
            with self.subTest(refunds=refunds):
                with self.assertRaisesRegex(ValueError, error):
                    attribute_paid_token_revenue(paid_topups=[], token_debits=[debit, following_debit],
                                                 token_refunds=refunds)

    def test_reporting_period_keeps_opening_fifo_lots_and_uses_half_open_moscow_window(self):
        from analytics.token_revenue_attribution import attribute_paid_token_revenue_for_period
        start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        end = datetime(2027, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        result = attribute_paid_token_revenue_for_period(
            paid_topups=[{"user_id": 1, "payment_id": "november-topup", "tokens": 10,
                          "amount_rub": "100", "credited_at": datetime(2026, 11, 20, tzinfo=timezone.utc)}],
            token_debits=[
                {"user_id": 1, "charge_id": "at-start", "tokens": 4, "model": "Seedance",
                 "charged_at": start},
                {"user_id": 1, "charge_id": "at-end", "tokens": 2, "model": "Kling",
                 "charged_at": end},
            ],
            # A later refund must not rewrite the already closed December period.
            token_refunds=[{"user_id": 1, "charge_id": "at-start", "tokens": 4,
                            "refunded_at": end + timedelta(days=2)}],
            start_at=start, end_at=end, full_history_verified=True,
        )
        self.assertTrue(result["period_complete"])
        self.assertEqual(result["period_revenue_rub"], Decimal("40"))
        self.assertEqual([row["model"] for row in result["models"]], ["Seedance"])
        self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("40"))
        self.assertEqual(result["reporting_timezone"], "Europe/Moscow")
        self.assertEqual(result["period_start"], "2026-12-01T00:00:00+03:00")
        self.assertEqual(result["period_end_exclusive"], "2027-01-01T00:00:00+03:00")

    def test_refund_inside_period_reverses_debit_but_missing_history_blocks_total(self):
        from analytics.token_revenue_attribution import attribute_paid_token_revenue_for_period
        start, end = self.t0, self.t2
        events = dict(
            paid_topups=[{"user_id": 1, "payment_id": "p1", "tokens": 10,
                          "amount_rub": "100", "credited_at": self.t0}],
            token_debits=[{"user_id": 1, "charge_id": "c1", "tokens": 5,
                           "model": "Kling", "charged_at": self.t1}],
            token_refunds=[{"user_id": 1, "charge_id": "c1", "tokens": 5,
                            "refunded_at": self.t2 - timedelta(hours=1)}],
            start_at=start, end_at=end,
        )
        verified = attribute_paid_token_revenue_for_period(**events, full_history_verified=True)
        self.assertTrue(verified["period_complete"])
        self.assertEqual(verified["period_revenue_rub"], Decimal("0"))
        unverified = attribute_paid_token_revenue_for_period(**events, full_history_verified=False)
        self.assertFalse(unverified["period_complete"])
        self.assertIsNone(unverified["period_revenue_rub"])

    def test_reporting_period_rejects_naive_or_reversed_boundaries(self):
        from analytics.token_revenue_attribution import attribute_paid_token_revenue_for_period
        common = dict(paid_topups=[], token_debits=[], full_history_verified=True)
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            attribute_paid_token_revenue_for_period(
                **common, start_at=datetime(2026, 12, 1),
                end_at=self.t1,
            )
        with self.assertRaisesRegex(ValueError, "precede"):
            attribute_paid_token_revenue_for_period(
                **common, start_at=self.t1, end_at=self.t0,
            )

    def test_same_owner_paid_topups_with_same_timestamp_are_rejected(self):
        credited = self.t0
        topups = [
            {"user_id": 1, "payment_id": "p1", "tokens": 2, "amount_rub": "12",
             "credited_at": credited},
            {"user_id": 1, "payment_id": "p2", "tokens": 3, "amount_rub": "15",
             "credited_at": credited},
        ]
        with self.assertRaisesRegex(ValueError, "Paid credit order is ambiguous"):
            attribute_paid_token_revenue(paid_topups=topups, token_debits=[])

    def test_same_owner_bonus_credits_with_same_timestamp_are_rejected(self):
        bonuses = [
            {"user_id": 1, "bonus_id": "b1", "tokens": 2, "credited_at": self.t0},
            {"user_id": 1, "bonus_id": "b2", "tokens": 3, "credited_at": self.t0},
        ]
        with self.assertRaisesRegex(ValueError, "Paid and bonus credit order is ambiguous"):
            attribute_paid_token_revenue(paid_topups=[], token_debits=[], bonus_credits=bonuses)

    def test_paid_and_bonus_credits_with_same_owner_and_time_need_source_order(self):
        payment = {"user_id": 1, "payment_id": "p1", "tokens": 2, "amount_rub": "12",
                   "credited_at": self.t0}
        bonus = {"user_id": 1, "bonus_id": "b1", "tokens": 3, "credited_at": self.t0}
        with self.assertRaisesRegex(ValueError, "Paid and bonus credit order is ambiguous"):
            attribute_paid_token_revenue(paid_topups=[payment], token_debits=[], bonus_credits=[bonus])


if __name__ == "__main__":
    unittest.main()
