import unittest
from contextlib import contextmanager
from decimal import Decimal

from nano_banana_3_usage import (
    normalize_usage, persist_usage_state, ingest_nano_banana_3_analytics,
    UsageEvidenceConflict,
)

TASK = {"taskId": "kie-task-1", "model": "nano-banana-3", "state": "success",
        "creditsConsumed": 4.5, "completeTime": 1790000000000}
JOB = {"provider": "nano_banana_3", "model": "nano-banana-3", "generation_id": "generation-1",
       "charge_ref_id": "charge-1", "charge_tokens": 3, "charge_fingerprint": "fingerprint",
       "charge_reason": "nano_banana_3", "refund_reason": "nano_banana_3_refund",
       "resume_task_id": "kie-task-1", "resolution": "2K"}


class FakeRedis:
    def __init__(self): self.data = {}
    async def get(self, key): return self.data.get(key)
    async def set(self, key, value, nx=False):
        if nx and key in self.data: return False
        self.data[key] = value
        return True
    async def eval(self, script, numkeys, key, old, new):
        if self.data.get(key) == old:
            self.data[key] = new
            return 1
        return 0


class Cursor:
    def __init__(self, rows): self.rows = rows; self.calls = []
    def execute(self, sql, args=None): self.calls.append((sql, args))
    def fetchall(self): return self.rows
    def __enter__(self): return self
    def __exit__(self, *args): return False


class Ledger:
    def __init__(self, rows): self.cursor_obj = Cursor(rows)
    @contextmanager
    def transaction(self): yield
    def cursor(self): return self.cursor_obj


class Analytics:
    def __init__(self): self.calls = []
    @contextmanager
    def transaction(self): yield
    def execute(self, sql, args):
        self.calls.append((sql, args))
        class Result:
            def fetchone(self): return (True,)
        return Result()


def ledger_row(reason="nano_banana_3", amount=-3, provider="kie", model="nano-banana-3", fingerprint="fingerprint"):
    return ("charge-1", reason, amount, {
        "provider": provider, "model": model, "origin": "workspace_image",
        "request_fingerprint": fingerprint,
    }, "2026-12-12T00:00:00Z")


class UsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.usage = normalize_usage(TASK, expected_task_id="kie-task-1", resolution="2K")

    async def test_exact_kie_credits_and_task_identity(self):
        self.assertEqual(self.usage["credits_consumed"], Decimal("4.5"))
        self.assertEqual(self.usage["usage_unit"], "kie_credit")
        with self.assertRaises(UsageEvidenceConflict):
            normalize_usage({**TASK, "taskId": "other"}, expected_task_id="kie-task-1", resolution="2K")
        with self.assertRaises(UsageEvidenceConflict):
            normalize_usage({**TASK, "model": "other"}, expected_task_id="kie-task-1", resolution="2K")

    async def test_missing_credits_remain_unknown(self):
        usage = normalize_usage({k:v for k,v in TASK.items() if k != "creditsConsumed"},
                                expected_task_id="kie-task-1", resolution="2K")
        self.assertIsNone(usage["credits_consumed"])

    async def test_invalid_credits_rejected(self):
        for value in (True, -1, float("nan"), "4"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_usage({**TASK, "creditsConsumed": value},
                                expected_task_id="kie-task-1", resolution="2K")

    async def test_redis_persistence_is_idempotent(self):
        redis = FakeRedis()
        first = await persist_usage_state(redis, JOB, self.usage)
        second = await persist_usage_state(redis, JOB, {**self.usage, "observed_at": "later"})
        self.assertEqual(first["credits_consumed"], Decimal("4.5"))
        self.assertEqual(second["credits_consumed"], "4.5")
        self.assertEqual(len(redis.data), 1)

    async def test_missing_usage_can_be_filled_once(self):
        redis = FakeRedis()
        await persist_usage_state(redis, JOB, {**self.usage, "credits_consumed": None})
        saved = await persist_usage_state(redis, JOB, self.usage)
        self.assertEqual(saved["credits_consumed"], "4.5")

    async def test_conflicting_usage_is_rejected(self):
        redis = FakeRedis()
        await persist_usage_state(redis, JOB, self.usage)
        with self.assertRaises(UsageEvidenceConflict):
            await persist_usage_state(redis, JOB, {**self.usage, "credits_consumed": Decimal("5")})

    async def test_analytics_ingestion_uses_separate_read_only_ledger(self):
        ledger = Ledger([ledger_row()])
        analytics = Analytics()
        result = ingest_nano_banana_3_analytics(analytics, ledger, job=JOB, usage=self.usage)
        self.assertTrue(result["generation_inserted"])
        self.assertTrue(result["usage_inserted"])
        self.assertEqual(result["usage_quantity"], "4.5")
        self.assertIsNone(result["provider_cost_rub"])
        self.assertEqual(len(analytics.calls), 2)
        self.assertIn("SET TRANSACTION READ ONLY", ledger.cursor_obj.calls[0][0])

    async def test_missing_credits_writes_task_evidence_only(self):
        ledger = Ledger([ledger_row()])
        analytics = Analytics()
        result = ingest_nano_banana_3_analytics(
            analytics, ledger, job=JOB, usage={**self.usage, "credits_consumed": None})
        self.assertTrue(result["generation_inserted"])
        self.assertIsNone(result["usage_inserted"])
        self.assertEqual(len(analytics.calls), 1)
        self.assertIsNone(result["provider_cost_rub"])

    async def test_ledger_reason_model_fingerprint_and_amount_are_verified(self):
        rows = [ledger_row(reason="wan3_video"), ledger_row(amount=-4),
                ledger_row(provider="other"), ledger_row(fingerprint="wrong")]
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                ingest_nano_banana_3_analytics(Analytics(), Ledger([row]), job=JOB, usage=self.usage)

    async def test_duplicate_or_missing_ledger_rows_are_rejected(self):
        for rows in ([], [ledger_row(), ledger_row()]):
            with self.assertRaises(ValueError):
                ingest_nano_banana_3_analytics(Analytics(), Ledger(rows), job=JOB, usage=self.usage)

    async def test_same_connection_is_rejected(self):
        analytics = Analytics()
        with self.assertRaises(ValueError):
            ingest_nano_banana_3_analytics(analytics, analytics, job=JOB, usage=self.usage)
