import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from analytics.token_revenue_attribution import (
    attribute_paid_token_revenue,
    attribute_paid_token_revenue_for_period,
)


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
                {"user_id": 1, "charge_id": "at-start", "tokens": 4, "model": " Seedance ",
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


class BalanceTransferAttributionTests(unittest.TestCase):
    def test_partial_refunds_replay_by_timestamp_when_supplied_in_reverse(self):
        result = attribute_paid_token_revenue(
            paid_topups=[
                dict(user_id=1, payment_id="old", tokens=1, amount_rub="2", credited_at=self.start),
                dict(user_id=1, payment_id="middle", tokens=1, amount_rub="5",
                     credited_at=self.start + timedelta(hours=1)),
                dict(user_id=1, payment_id="new", tokens=2, amount_rub="14",
                     credited_at=self.start + timedelta(hours=2)),
            ],
            token_debits=[
                dict(user_id=1, charge_id="telegram", tokens=3, model="Suno",
                     charged_at=self.merge_at - timedelta(hours=1)),
                dict(user_id=2, charge_id="between", tokens=2, model="Workspace",
                     charged_at=self.merge_at + timedelta(hours=2)),
                dict(user_id=2, charge_id="after", tokens=1, model="Workspace",
                     charged_at=self.merge_at + timedelta(hours=4)),
            ],
            token_refunds=[
                dict(user_id=2, charge_id="telegram", refund_event_id="later", tokens=1,
                     refunded_at=self.merge_at + timedelta(hours=3)),
                dict(user_id=2, charge_id="telegram", refund_event_id="earlier", tokens=1,
                     refunded_at=self.merge_at + timedelta(hours=1)),
            ],
            verified_balance_transfers=[{**self.transfer, "tokens": 1}],
        )
        self.assertEqual(
            [(row["charge_id"], row["payment_id"], row["attributed_revenue_rub"]) for row in result["allocations"]],
            [("telegram", "old", Decimal("2")), ("between", "new", Decimal("14")),
             ("after", "middle", Decimal("5"))],
        )

    def test_partial_cross_balance_refund_restores_last_lot_at_original_cost(self):
        result = attribute_paid_token_revenue(
            paid_topups=[
                dict(user_id=1, payment_id="old", tokens=1, amount_rub="2", credited_at=self.start),
                dict(user_id=1, payment_id="new", tokens=2, amount_rub="10",
                     credited_at=self.start + timedelta(hours=1)),
            ],
            token_debits=[
                dict(user_id=1, charge_id="telegram", tokens=2, model="Suno",
                     charged_at=self.merge_at - timedelta(hours=1)),
                dict(user_id=2, charge_id="workspace", tokens=1, model="Workspace",
                     charged_at=self.merge_at + timedelta(hours=2)),
            ],
            token_refunds=[dict(user_id=2, charge_id="telegram", tokens=1,
                                refunded_at=self.merge_at + timedelta(hours=1))],
            verified_balance_transfers=[{**self.transfer, "tokens": 1}],
        )
        self.assertEqual({row["model"]: row["attributed_revenue_rub"] for row in result["models"]},
                         {"Suno": Decimal("2"), "Workspace": Decimal("5")})
        self.assertEqual(result["unconsumed_paid_tokens"], 1)

    def setUp(self):
        self.start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.merge_at = self.start + timedelta(days=3)
        self.telegram_topup = dict(user_id=1, payment_id="telegram-topup", tokens=5,
                                   amount_rub="10", credited_at=self.start)
        self.workspace_topup = dict(user_id=2, payment_id="workspace-topup", tokens=4,
                                    amount_rub="20", credited_at=self.start + timedelta(days=2))
        self.transfer = dict(transfer_id="merge", source_user_id=1, target_user_id=2,
                             tokens=5, transferred_at=self.merge_at)

    def test_workspace_consumes_transferred_paid_and_bonus_lots_in_acquisition_order(self):
        telegram_charge = dict(user_id=1, charge_id="telegram", tokens=2, model="Suno",
                               charged_at=self.merge_at - timedelta(hours=1))
        workspace_charge = dict(user_id=2, charge_id="workspace", tokens=6, model="Kling",
                                charged_at=self.merge_at + timedelta(hours=1))
        result = attribute_paid_token_revenue(
            paid_topups=[self.workspace_topup, self.telegram_topup],
            bonus_credits=[dict(user_id=1, bonus_id="grant", tokens=2,
                                credited_at=self.start + timedelta(days=1))],
            token_debits=[workspace_charge, telegram_charge],
            verified_balance_transfers=[self.transfer],
        )
        self.assertEqual(
            [(row["charge_id"], row["payment_id"], row["tokens"]) for row in result["allocations"]],
            [("telegram", "telegram-topup", 2), ("workspace", "telegram-topup", 3),
             ("workspace", "workspace-topup", 1)],
        )
        self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("11"))
        self.assertEqual(result["bonus_tokens_used"], 2)
        self.assertEqual(result["unconsumed_paid_tokens"], 3)

    def test_period_replays_opening_transfer_and_excludes_transfer_at_end(self):
        charge_at = self.merge_at + timedelta(hours=2)
        events = dict(
            paid_topups=[self.telegram_topup],
            token_debits=[dict(user_id=2, charge_id="workspace", tokens=3, model="Suno",
                               charged_at=charge_at)],
            verified_balance_transfers=[self.transfer], full_history_verified=True,
        )
        invalid_at_boundary = {**events, "verified_balance_transfers": [{**self.transfer, "tokens": 4}]}
        before_merge = attribute_paid_token_revenue_for_period(
            **invalid_at_boundary, start_at=self.start, end_at=self.merge_at,
        )
        after_merge = attribute_paid_token_revenue_for_period(
            **events, start_at=charge_at, end_at=charge_at + timedelta(hours=1),
        )
        self.assertEqual(before_merge["period_revenue_rub"], Decimal("0"))
        self.assertEqual(after_merge["period_revenue_rub"], Decimal("6"))

    def test_inconsistent_transfer_evidence_is_rejected(self):
        for transfer, message in (
            ({**self.transfer, "tokens": 4}, "full remaining source balance"),
            ({**self.transfer, "transferred_at": self.start}, "transfer order is ambiguous"),
            ({**self.transfer, "target_user_id": 1}, "distinct owners"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                attribute_paid_token_revenue(paid_topups=[self.telegram_topup], token_debits=[],
                                             verified_balance_transfers=[transfer])
        tied_topup = {**self.workspace_topup, "credited_at": self.start}
        with self.assertRaisesRegex(ValueError, "merged lots is ambiguous"):
            attribute_paid_token_revenue(paid_topups=[self.telegram_topup, tied_topup], token_debits=[],
                                         verified_balance_transfers=[self.transfer])

    def test_transfer_rejects_unexplained_history_and_a_refund_spanning_the_transfer(self):
        charge = dict(user_id=1, charge_id="telegram", tokens=1, model="Suno",
                      charged_at=self.merge_at - timedelta(hours=1))
        refund = dict(user_id=1, charge_id="telegram", tokens=1,
                      refunded_at=self.merge_at + timedelta(hours=1))
        with self.assertRaisesRegex(ValueError, "held refund lots"):
            attribute_paid_token_revenue(
                paid_topups=[self.telegram_topup], token_debits=[charge], token_refunds=[refund],
                verified_balance_transfers=[{**self.transfer, "tokens": 4}],
            )
        with self.assertRaisesRegex(ValueError, "complete FIFO history"):
            attribute_paid_token_revenue(
                paid_topups=[self.telegram_topup], token_debits=[{**charge, "user_id": 2}],
                verified_balance_transfers=[self.transfer],
            )


if __name__ == "__main__":
    unittest.main()
