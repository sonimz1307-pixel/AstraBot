import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, call

from analytics.token_revenue_reconciliation import _verify_full_history, reconcile_token_revenue


class StagingReplayIsolationTests(unittest.TestCase):
    def test_staging_replay_rejects_other_databases_before_reading_the_ledger(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("other_billing_database",)

        with self.assertRaisesRegex(ValueError, "requires the synthetic billing database"):
            reconcile_token_revenue(connection, generation_entries=[], replay_full_history=True,
                                    replay_staging_merges=True)

        self.assertEqual(cursor.execute.call_args_list, [
            call("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"),
            call("SET LOCAL statement_timeout = '3s'"),
            call("SELECT current_database()"),
        ])


class _ReadOnlyCursor:
    def __init__(self, history, balances):
        self.results = [history, balances]
        self.statements = []

    def execute(self, query, params):
        self.statements.append((query, params))

    def fetchall(self):
        return self.results.pop(0)


class TokenRevenueHistoryVerificationTests(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 4, 1, tzinfo=timezone.utc)
        self.owners = {10}
        self.aliases = {20}
        self.classified = {"topup-1", "charge-1"}
        self.refunds = {"refund-1": "charge-1"}
        self.times = [self.at, self.at.replace(minute=1), self.at.replace(minute=2),
                      self.at.replace(minute=3)]
        self.bonus = {
            "bonus-1": {
                "user_id": 10,
                "tokens": 5,
                "credited_at": self.times[3],
                "reason": "welcome_grant",
            }
        }
        self.history = [
            ("topup-1", 10, 100, self.times[0], "yookassa_topup", "payment-1"),
            ("charge-1", 10, -10, self.times[1], "image_generation", None),
            ("refund-1", 10, 10, self.times[2], "image_generation_refund", None),
            ("bonus-1", 10, 5, self.times[3], "welcome_grant", None),
        ]

    def run_verification(self, history=None, balances=None):
        cursor = _ReadOnlyCursor(
            self.history if history is None else history,
            [(10, 105)] if balances is None else balances,
        )
        result = _verify_full_history(
            cursor, self.owners, self.aliases, self.classified, self.refunds, self.bonus,
        )
        return result, cursor

    def test_exact_workspace_id_takes_precedence_over_equal_telegram_id(self):
        from analytics.token_revenue_reconciliation import _resolve_workspace_owner
        self.assertEqual(_resolve_workspace_owner(10, {10}, {10: {20}}), 10)

    def test_unambiguous_exact_workspace_id_is_preserved(self):
        from analytics.token_revenue_reconciliation import _resolve_workspace_owner
        self.assertEqual(_resolve_workspace_owner(10, {10}, {10: {10}}), 10)

    def test_single_telegram_alias_resolves_to_workspace_account(self):
        from analytics.token_revenue_reconciliation import _resolve_workspace_owner
        self.assertEqual(_resolve_workspace_owner(10, set(), {10: {20}}), 20)

    def test_multiple_telegram_aliases_are_rejected(self):
        from analytics.token_revenue_reconciliation import _resolve_workspace_owner
        with self.assertRaisesRegex(ValueError, "multiple workspace accounts"):
            _resolve_workspace_owner(10, set(), {10: {20, 30}})

    def test_complete_history_must_match_classified_ids_and_current_balance(self):
        (refunds, bonuses), cursor = self.run_verification()
        self.assertEqual(len(cursor.statements), 2)
        self.assertEqual(refunds[0]["charge_id"], "charge-1")
        self.assertEqual(refunds[0]["tokens"], 10)
        self.assertEqual(bonuses[0]["bonus_id"], "bonus-1")
        self.assertEqual(bonuses[0]["tokens"], 5)

    def test_linked_alias_history_blocks_separate_fifo_replay(self):
        history = self.history + [
            ("alias-topup-1", 20, 5, self.times[0].replace(minute=4),
             "legacy_credit", None),
            ("alias-charge-1", 20, -5, self.times[0].replace(minute=5),
             "legacy_debit", None),
        ]
        with self.assertRaisesRegex(ValueError, "canonical FIFO replay"):
            self.run_verification(history=history, balances=[(10, 105), (20, 0)])

    def test_unclassified_ledger_entry_blocks_full_history(self):
        history = self.history + [
            ("unknown-1", 10, 1, self.at.replace(minute=4), "manual_adjustment", None),
        ]
        with self.assertRaisesRegex(ValueError, "missing or unclassified ledger entries"):
            self.run_verification(history=history, balances=[(10, 106)])

    def test_missing_ledger_entry_blocks_full_history(self):
        with self.assertRaisesRegex(ValueError, "missing or unclassified ledger entries"):
            self.run_verification(history=self.history[:-1], balances=[(10, 100)])

    def test_balance_mismatch_blocks_full_history(self):
        with self.assertRaisesRegex(ValueError, "does not match the recorded balance"):
            self.run_verification(balances=[(10, 104)])

    def test_bonus_evidence_must_match_exact_ledger_credit(self):
        history = list(self.history)
        history[-1] = ("bonus-1", 10, 6, self.times[3], "welcome_grant", None)
        with self.assertRaisesRegex(ValueError, "does not match the balance ledger"):
            self.run_verification(history=history, balances=[(10, 106)])


    def test_same_owner_same_timestamp_entries_are_rejected_as_ambiguous(self):
        history = list(self.history)
        history[1] = ("charge-1", 10, -10, self.times[0], "image_generation", None)
        with self.assertRaisesRegex(ValueError, "ambiguous same-timestamp entries"):
            self.run_verification(history=history, balances=[(10, 105)])

    def test_negative_intermediate_balance_blocks_replay(self):
        history = [
            ("charge-1", 10, -10, self.times[0], "image_generation", None),
            ("topup-1", 10, 100, self.times[1], "yookassa_topup", "payment-1"),
            ("refund-1", 10, 10, self.times[2], "image_generation_refund", None),
            ("bonus-1", 10, 5, self.times[3], "welcome_grant", None),
        ]
        with self.assertRaisesRegex(ValueError, "zero opening balance"):
            self.run_verification(history=history, balances=[(10, 105)])


if __name__ == "__main__":
    unittest.main()
