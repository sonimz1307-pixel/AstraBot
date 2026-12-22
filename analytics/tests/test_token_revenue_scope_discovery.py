import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from analytics.token_revenue_scope_discovery import discover_token_revenue_scope


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.statements = []
        self.params = None

    def execute(self, statement, params=None):
        self.statements.append(statement)
        if params is not None:
            self.params = params

    def fetchall(self):
        if self.statements and "FROM public.workspace_accounts" in self.statements[-1]:
            return []
        return self.rows


class FakeConnection:
    def __init__(self, rows):
        self.cursor_instance = FakeCursor(rows)
        self.transactions = 0

    @contextmanager
    def transaction(self):
        self.transactions += 1
        yield

    @contextmanager
    def cursor(self):
        yield self.cursor_instance


class TokenRevenueScopeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.end = datetime(2027, 1, 1, tzinfo=timezone.utc)

    def test_discovers_yookassa_payment_and_provider_generation_read_only(self):
        billing = FakeConnection([
            ("ledger-1", 10, 100, "yookassa_topup", "payment-ref", {"payment_id": "pay-1"}, self.start),
            ("ledger-2", 10, -5, "seedance25_video", "charge-1", {}, self.start.replace(minute=1)),
            ("ledger-3", 10, 5, "seedance25_video_refund", "charge-1", {}, self.start.replace(minute=2)),
        ])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertEqual(result["payment_ids"], ["pay-1"])
        self.assertEqual(result["generation_entries"], [{
            "generation_ref": "task-1",
            "model": "Seedance 2.5",
            "charge_ref": "charge-1",
            "charge_reason": "seedance25_video",
            "status": "success",
        }])
        self.assertTrue(result["is_discovery_complete"])
        self.assertFalse(any(
            item.get("ledger_id") == "ledger-3" for item in result["blockers"]
        ))
        self.assertEqual(result["billing_owner_count"], 1)
        self.assertEqual(billing.transactions, 1)
        self.assertEqual(staging.transactions, 1)
        self.assertTrue(any("READ ONLY" in sql for sql in billing.cursor_instance.statements))
        self.assertTrue(any("READ ONLY" in sql for sql in staging.cursor_instance.statements))
        self.assertTrue(any(
            "created_at >= %s AND created_at < %s" in sql
            for sql in billing.cursor_instance.statements
        ))
        self.assertTrue(any(
            "WHERE telegram_user_id = ANY(%s::bigint[])" in sql
            for sql in billing.cursor_instance.statements
        ))

    def test_includes_pre_period_topup_for_current_period_owner(self):
        class SequencedCursor(FakeCursor):
            def __init__(self, result_sets):
                super().__init__([])
                self.result_sets = list(result_sets)

            def fetchall(self):
                if self.statements and "FROM public.workspace_accounts" in self.statements[-1]:
                    return []
                return self.result_sets.pop(0)

        class SequencedConnection(FakeConnection):
            def __init__(self, result_sets):
                self.cursor_instance = SequencedCursor(result_sets)
                self.transactions = 0

        current_charge = (
            "ledger-current-charge", 10, -5, "seedance25_video",
            "charge-1", {}, self.start.replace(hour=1),
        )
        historical_topup = (
            "ledger-old-topup", 10, 100, "yookassa_topup",
            "payment-ref", {"payment_id": "pay-old"}, self.start.replace(day=1, month=10),
        )
        billing = SequencedConnection([[current_charge], [historical_topup, current_charge]])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertEqual(result["payment_ids"], ["pay-old"])
        self.assertEqual(result["period_ledger_event_count"], 1)
        self.assertEqual(result["history_ledger_event_count"], 2)
        self.assertEqual(result["discovered_generation_charge_count"], 1)
        self.assertEqual(billing.transactions, 1)
        self.assertTrue(any(
            "WHERE telegram_user_id = ANY(%s::bigint[])" in sql
            for sql in billing.cursor_instance.statements
        ))

    def test_refund_with_wrong_charge_reference_blocks_discovery(self):
        billing = FakeConnection([
            ("ledger-charge", 10, -5, "seedance25_video", "charge-1", {}, self.start),
            ("ledger-refund", 10, 5, "seedance25_video_refund", "charge-other", {}, self.start.replace(minute=1)),
        ])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {
                "ledger_id": "ledger-refund",
                "charge_ref": "charge-other",
                "reason": "unlinked_or_mismatched_generation_token_refund",
            },
            result["blockers"],
        )

    def test_refund_with_wrong_generation_reason_blocks_discovery(self):
        billing = FakeConnection([
            ("ledger-charge", 10, -5, "seedance25_video", "charge-1", {}, self.start),
            ("ledger-refund", 10, 5, "kling_rollback", "charge-1", {}, self.start.replace(minute=1)),
        ])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {
                "ledger_id": "ledger-refund",
                "charge_ref": "charge-1",
                "reason": "unlinked_or_mismatched_generation_token_refund",
            },
            result["blockers"],
        )

    def test_period_ledger_event_missing_from_owner_history_blocks_discovery(self):
        class SequencedCursor(FakeCursor):
            def __init__(self, result_sets):
                super().__init__([])
                self.result_sets = list(result_sets)

            def fetchall(self):
                if self.statements and "FROM public.workspace_accounts" in self.statements[-1]:
                    return []
                return self.result_sets.pop(0)

        class SequencedConnection(FakeConnection):
            def __init__(self, result_sets):
                self.cursor_instance = SequencedCursor(result_sets)
                self.transactions = 0

        current_charge = (
            "ledger-period", 10, -5, "seedance25_video",
            "charge-1", {}, self.start.replace(hour=1),
        )
        billing = SequencedConnection([[current_charge], []])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"reason": "reporting_period_ledger_missing_from_owner_history"},
            result["blockers"],
        )
        self.assertEqual(result["period_ledger_event_count"], 1)
        self.assertEqual(result["history_ledger_event_count"], 0)

    def test_invalid_period_owner_is_not_silently_excluded(self):
        billing = FakeConnection([
            ("ledger-invalid", None, -5, "seedance25_video", "charge-invalid", {}, self.start),
        ])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"ledger_id": "ledger-invalid", "reason": "invalid_ledger_owner_in_reporting_period"},
            result["blockers"],
        )
        self.assertEqual(result["period_ledger_event_count"], 1)
        self.assertEqual(result["history_ledger_event_count"], 0)

    def test_duplicate_yookassa_payment_reference_blocks_discovery(self):
        billing = FakeConnection([
            ("ledger-1", 10, 100, "yookassa_topup", "payment-ref-1", {"payment_id": "pay-duplicate"}, self.start),
            ("ledger-2", 11, 100, "yookassa_topup", "payment-ref-2", {"payment_id": "pay-duplicate"}, self.start.replace(minute=1)),
        ])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertEqual(result["payment_ids"], ["pay-duplicate"])
        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {
                "ledger_id": "ledger-2",
                "reason": "duplicate_yookassa_payment_reference",
            },
            result["blockers"],
        )
        self.assertEqual(staging.transactions, 0)

    def test_unclassified_credit_debit_and_tbank_requirements_fail_closed(self):
        billing = FakeConnection([
            ("ledger-1", 10, 20, "welcome_bonus", "bonus-ref", {}, self.start),
            ("ledger-2", 10, -2, "unknown_generation_reason", "charge-2", {}, self.start.replace(minute=1)),
            ("ledger-3", 10, 50, "tbank_topup", "order-1", {}, self.start.replace(minute=2)),
        ])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        reasons = {item["reason"] for item in result["blockers"]}
        self.assertIn("unclassified_positive_credit", reasons)
        self.assertIn("unclassified_token_debit", reasons)
        self.assertIn("tbank_settlement_manifest_required", reasons)
        self.assertTrue(result["bonus_manifest_required"])
        self.assertTrue(result["tbank_manifest_required"])
        self.assertEqual(staging.transactions, 0)

    def test_missing_provider_evidence_blocks_generation_discovery(self):
        billing = FakeConnection([
            ("ledger-1", 10, -3, "seedance25_video", "charge-1", {}, self.start),
        ])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertEqual(result["blockers"], [
            {"charge_ref": "charge-1", "reason": "provider_task_evidence_missing"}
        ])

    def test_nonterminal_provider_status_blocks_discovery(self):
        billing = FakeConnection([
            ("ledger-1", 10, -3, "seedance25_video", "charge-1", {}, self.start),
        ])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["running"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"charge_ref": "charge-1", "reason": "provider_status_unconfirmed"},
            result["blockers"],
        )
        self.assertEqual(result["generation_entries"], [])

    def test_failed_provider_task_requires_linked_token_refund_reconciliation(self):
        billing = FakeConnection([
            ("ledger-1", 10, -3, "seedance25_video", "charge-1", {}, self.start),
        ])
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["failed"]),
        ])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertEqual(result["generation_entries"], [])
        self.assertIn(
            {
                "charge_ref": "charge-1",
                "reason": "provider_failure_requires_linked_token_refund_reconciliation",
            },
            result["blockers"],
        )

    def test_naive_ledger_timestamp_blocks_discovery(self):
        billing = FakeConnection([
            ("ledger-naive", 10, 100, "yookassa_topup", "payment-ref",
             {"payment_id": "pay-1"}, datetime(2026, 12, 1, 10, 0)),
        ])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"ledger_id": "ledger-naive", "reason": "invalid_ledger_timestamp"},
            result["blockers"],
        )
        self.assertEqual(result["payment_ids"], [])

    def test_naive_reporting_timestamps_are_rejected(self):
        billing = FakeConnection([])
        staging = FakeConnection([])
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            discover_token_revenue_scope(
                billing, staging,
                period_start=datetime(2026, 12, 1),
                period_end=self.end,
            )
        self.assertEqual(billing.transactions, 0)


    def test_empty_ledger_period_requires_independent_zero_activity_evidence(self):
        billing = FakeConnection([])
        staging = FakeConnection([])

        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"reason": "empty_ledger_period_requires_independent_zero_activity_evidence"},
            result["blockers"],
        )
        self.assertEqual(result["payment_ids"], [])
        self.assertEqual(result["generation_entries"], [])
        self.assertEqual(staging.transactions, 0)


    def test_safe_zero_balance_alias_history_is_enumerated(self):
        class AliasCursor(FakeCursor):
            def fetchall(self):
                statement = self.statements[-1] if self.statements else ""
                if "created_at >= %s AND created_at < %s" in statement:
                    return [
                        ("ledger-charge", 99, -5, "seedance25_video",
                         "charge-1", {}, datetime(2026, 12, 1, 1, tzinfo=timezone.utc)),
                    ]
                if "FROM public.workspace_accounts account" in statement:
                    return [(99, 10, False, False)]
                if "WHERE telegram_user_id = ANY(%s::bigint[])" in statement:
                    ids = self.params[0]
                    if ids == [99]:
                        return [
                            ("ledger-charge", 99, -5, "seedance25_video",
                             "charge-1", {}, datetime(2026, 12, 1, 1, tzinfo=timezone.utc)),
                        ]
                    if ids == [10]:
                        return [
                            ("ledger-topup", 10, 100, "yookassa_topup",
                             "payment-ref", {"payment_id": "pay-old"},
                             datetime(2026, 10, 1, tzinfo=timezone.utc)),
                        ]
                return []

        class AliasConnection(FakeConnection):
            def __init__(self):
                self.cursor_instance = AliasCursor([])
                self.transactions = 0

        billing = AliasConnection()
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])
        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertEqual(result["payment_ids"], ["pay-old"])
        self.assertEqual(result["discovered_generation_charge_count"], 1)
        self.assertEqual(result["linked_workspace_alias_history_enumerated_count"], 1)
        self.assertIn({
            "telegram_user_id": 10,
            "alias_history_event_count": 1,
            "reason": "linked_workspace_alias_history_requires_canonical_fifo_replay",
        }, result["blockers"])
        self.assertEqual(result["linked_workspace_aliases"], [{
            "account_id": 99,
            "telegram_user_id": 10,
        }])
        self.assertTrue(any(
            "WHERE telegram_user_id = ANY(%s::bigint[])" in sql
            for sql in billing.cursor_instance.statements
        ))

    def test_transfer_reference_reports_evidence_without_enabling_fifo_replay(self):
        class AliasCursor(FakeCursor):
            def fetchall(self):
                statement = self.statements[-1]
                if "FROM public.workspace_accounts" in statement:
                    return [(99, 10, False, False)]
                if "WHERE telegram_user_id = ANY(%s::bigint[])" in statement:
                    return [row for row in self.rows if row[1] in self.params[0]]
                return list(self.rows)

        ref = str(uuid5(NAMESPACE_URL, "astrabot:balance-merge:10->99"))
        topup = ("topup", 10, 12, "yookassa_topup", "topup-ref", {"payment_id": "pay-1"}, self.start)
        moved_at = self.start.replace(minute=1)
        debit = ("merge-out", 10, -12, "balance_merge", ref, {}, moved_at)
        credit = ("merge-in", 99, 12, "balance_merge", ref, {}, moved_at)
        wrong_amount = ("merge-in", 99, 11, "balance_merge", ref, {}, moved_at)
        reversed_debit = ("merge-out", 99, -12, "balance_merge", ref, {}, moved_at)
        reversed_credit = ("merge-in", 10, 12, "balance_merge", ref, {}, moved_at)
        duplicate_credit = ("merge-in-duplicate", 99, 12, "balance_merge", ref, {}, moved_at)

        cases = (
            ([], "no_entries"),
            ([debit, credit], "observed_pair"),
            ([debit], "inconsistent_entries"),
            ([debit, wrong_amount], "inconsistent_entries"),
            ([reversed_debit, reversed_credit], "inconsistent_entries"),
            ([debit, credit, duplicate_credit], "inconsistent_entries"),
        )
        for entries, status in cases:
            with self.subTest(entries=entries):
                billing = FakeConnection([])
                billing.cursor_instance = AliasCursor([topup, *entries])
                result = discover_token_revenue_scope(
                    billing, FakeConnection([]), period_start=self.start, period_end=self.end,
                )
                self.assertEqual(result["linked_balance_transfer_evidence"], [{
                    "account_id": 99,
                    "telegram_user_id": 10,
                    "ref_id": ref,
                    "ledger_ids": sorted(row[0] for row in entries),
                    "status": status,
                }])
                self.assertFalse(result["is_discovery_complete"])
                self.assertEqual(result["payment_ids"], ["pay-1"])

    def test_telegram_period_owner_also_enumerates_canonical_workspace_history(self):
        class AliasCursor(FakeCursor):
            def fetchall(self):
                statement = self.statements[-1] if self.statements else ""
                if "created_at >= %s AND created_at < %s" in statement:
                    return [
                        ("ledger-period-charge", 10, -5, "seedance25_video",
                         "charge-1", {}, datetime(2026, 12, 1, 1, tzinfo=timezone.utc)),
                    ]
                if "FROM public.workspace_accounts account" in statement:
                    return [(99, 10, False, False)]
                if "WHERE telegram_user_id = ANY(%s::bigint[])" in statement:
                    ids = self.params[0]
                    if ids == [10]:
                        return [
                            ("ledger-period-charge", 10, -5, "seedance25_video",
                             "charge-1", {}, datetime(2026, 12, 1, 1, tzinfo=timezone.utc)),
                        ]
                    if ids == [99]:
                        return [
                            ("ledger-account-topup", 99, 100, "yookassa_topup",
                             "payment-ref", {"payment_id": "pay-account"},
                             datetime(2026, 10, 1, tzinfo=timezone.utc)),
                        ]
                return []

        class AliasConnection(FakeConnection):
            def __init__(self):
                self.cursor_instance = AliasCursor([])
                self.transactions = 0

        billing = AliasConnection()
        staging = FakeConnection([
            ("task-1", "Seedance 2.5", "charge-1", "seedance25_video", ["success"]),
        ])
        result = discover_token_revenue_scope(
            billing, staging, period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertEqual(result["payment_ids"], ["pay-account"])
        self.assertEqual(result["discovered_generation_charge_count"], 1)
        self.assertEqual(result["linked_workspace_alias_history_enumerated_count"], 1)
        self.assertIn({
            "telegram_user_id": 10,
            "alias_history_event_count": 1,
            "reason": "linked_workspace_alias_history_requires_canonical_fifo_replay",
        }, result["blockers"])

    def test_nonzero_balance_alias_blocks_discovery(self):
        class AliasCursor(FakeCursor):
            def fetchall(self):
                if self.statements and "FROM public.workspace_accounts" in self.statements[-1]:
                    return [(99, 10, False, True)]
                return self.rows

        class AliasConnection(FakeConnection):
            def __init__(self, rows):
                self.cursor_instance = AliasCursor(rows)
                self.transactions = 0

        billing = AliasConnection([
            ("ledger-1", 99, 100, "yookassa_topup", "payment-ref",
             {"payment_id": "pay-1"}, self.start),
        ])
        result = discover_token_revenue_scope(
            billing, FakeConnection([]), period_start=self.start, period_end=self.end,
        )

        self.assertFalse(result["is_discovery_complete"])
        self.assertIn({
            "account_id": 99,
            "telegram_user_id": 10,
            "reason": "linked_workspace_alias_has_nonzero_balance",
        }, result["blockers"])
        self.assertEqual(result["linked_workspace_alias_history_enumerated_count"], 0)

    def test_workspace_account_without_telegram_link_is_not_an_alias_blocker(self):
        billing = FakeConnection([
            ("ledger-1", 99, 100, "yookassa_topup", "payment-ref",
             {"payment_id": "pay-1"}, self.start),
        ])
        result = discover_token_revenue_scope(
            billing, FakeConnection([]), period_start=self.start, period_end=self.end,
        )
        self.assertNotIn(
            "invalid_workspace_account_identity_mapping",
            {item["reason"] for item in result["blockers"]},
        )
        self.assertEqual(result["linked_workspace_alias_count"], 0)

    def test_invalid_workspace_identity_mapping_blocks_discovery(self):
        class InvalidAliasCursor(FakeCursor):
            def fetchall(self):
                if self.statements and "FROM public.workspace_accounts" in self.statements[-1]:
                    return [(None, 10, False, False)]
                return self.rows

        class InvalidAliasConnection(FakeConnection):
            def __init__(self, rows):
                self.cursor_instance = InvalidAliasCursor(rows)
                self.transactions = 0

        billing = InvalidAliasConnection([
            ("ledger-1", 10, 100, "yookassa_topup", "payment-ref",
             {"payment_id": "pay-1"}, self.start),
        ])
        result = discover_token_revenue_scope(
            billing, FakeConnection([]), period_start=self.start, period_end=self.end,
        )
        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {"reason": "invalid_workspace_account_identity_mapping"},
            result["blockers"],
        )
        self.assertEqual(result["linked_workspace_aliases"], [])
        self.assertEqual(result["linked_workspace_alias_count"], 0)


if __name__ == "__main__":
    unittest.main()
