import unittest
from contextlib import contextmanager
from datetime import datetime, timezone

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
        self.assertFalse(result["is_discovery_complete"])
        self.assertIn(
            {
                "ledger_id": "ledger-3",
                "charge_ref": "charge-1",
                "reason": "token_refund_requires_full_history_reconciliation",
            },
            result["blockers"],
        )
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


if __name__ == "__main__":
    unittest.main()
