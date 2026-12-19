import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import redis.asyncio as redis_async

import partner_campaign_counters as counters


class PartnerCampaignCounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_source_code_or_event_id_is_ignored(self):
        redis_factory = AsyncMock()
        self.assertFalse(await counters.record_campaign_visit(
            "NAB123", "unknown", "00000000-0000-0000-0000-000000000001",
            redis_factory=redis_factory,
        ))
        self.assertFalse(await counters.record_campaign_visit(
            "bad code", "telegram", "00000000-0000-0000-0000-000000000001",
            redis_factory=redis_factory,
        ))
        self.assertFalse(await counters.record_campaign_visit(
            "NAB123", "telegram", "not-a-uuid", redis_factory=redis_factory,
        ))
        redis_factory.assert_not_awaited()

    async def test_event_is_hashed_and_recorded_with_bounded_expiry(self):
        redis = MagicMock()
        redis.eval = AsyncMock(return_value=1)
        factory = AsyncMock(return_value=redis)
        now = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
        event_id = "00000000-0000-0000-0000-000000000001"
        self.assertTrue(await counters.record_campaign_visit(
            "NAB123", "telegram", event_id, redis_factory=factory, now=now,
        ))
        args = redis.eval.await_args.args
        self.assertEqual(args[1], 2)
        self.assertIn("NAB123", args[2])
        self.assertIn("telegram", args[2])
        self.assertEqual(len(args[4]), 64)
        self.assertNotIn(event_id, args)
        self.assertEqual(args[-3], int(datetime(2026, 12, 28, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(args[-2], int(datetime(2027, 3, 20, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(args[-1], counters.MAX_EVENTS_PER_SOURCE_PER_DAY)

    async def test_public_validation_rate_limit_allows_under_limit(self):
        redis = MagicMock()
        redis.eval = AsyncMock(return_value=1)
        factory = AsyncMock(return_value=redis)
        now = datetime(2026, 12, 19, 12, 34, tzinfo=timezone.utc)
        self.assertTrue(await counters.allow_campaign_validation("NAB123", redis_factory=factory, now=now))
        args = redis.eval.await_args.args
        self.assertEqual(args[1], 2)
        self.assertIn(":validation-rate:", args[2])
        self.assertIn(":validation-ref-rate:NAB123:", args[3])
        self.assertEqual(args[4], counters.MAX_VALIDATION_REQUESTS_PER_MINUTE)
        self.assertEqual(args[5], counters.MAX_VALIDATION_REQUESTS_PER_REF_PER_MINUTE)

    async def test_public_validation_rate_limit_rejects_over_limit(self):
        redis = MagicMock()
        redis.eval = AsyncMock(return_value=0)
        factory = AsyncMock(return_value=redis)
        self.assertFalse(await counters.allow_campaign_validation("NAB123", redis_factory=factory))

    async def test_public_validation_rate_limit_fails_closed_when_redis_unavailable(self):
        async def unavailable():
            raise RuntimeError("redis unavailable")
        self.assertFalse(await counters.allow_campaign_validation("NAB123", redis_factory=unavailable))

    async def test_duplicate_event_returns_false(self):
        redis = MagicMock()
        redis.eval = AsyncMock(return_value=0)
        factory = AsyncMock(return_value=redis)
        self.assertFalse(await counters.record_campaign_visit(
            "NAB123", "vk", "00000000-0000-0000-0000-000000000002",
            redis_factory=factory,
            now=datetime(2026, 12, 19, tzinfo=timezone.utc),
        ))

    async def test_read_returns_30_day_aggregate_by_allowlisted_source(self):
        redis = MagicMock()
        pipe = MagicMock()
        pipe.hgetall = MagicMock()
        pipe.execute = AsyncMock(return_value=[
            {"telegram": "2", "vk": "1", "unexpected": "99"}
        ] + [{}] * 29)
        redis.pipeline.return_value = pipe
        factory = AsyncMock(return_value=redis)
        result = await counters.read_campaign_visits(
            "NAB123", redis_factory=factory,
            now=datetime(2026, 12, 19, 12, tzinfo=timezone.utc),
        )
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["sources"]["telegram"], 2)
        self.assertEqual(result["sources"]["vk"], 1)
        self.assertNotIn("unexpected", result["sources"])
        self.assertEqual(len(result["daily"]), 30)
        self.assertIn("not unique people", result["unique_definition"])

    @unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "isolated Redis URL not configured")
    async def test_real_redis_atomic_dedup_capacity_and_validation_rate_limit(self):
        client = redis_async.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        minute = int(now.timestamp()) // 60
        seen_key = f"{counters.PREFIX}:seen:NAB123:telegram:{day}"
        counter_key = f"{counters.PREFIX}:day:NAB123:{day}"
        rate_key = f"{counters.PREFIX}:validation-rate:{minute}"\n        ref_rate_key = f"{counters.PREFIX}:validation-ref-rate:NAB123:{minute}"
        try:
            await client.delete(seen_key, counter_key, rate_key, ref_rate_key)
            event_id = "00000000-0000-0000-0000-000000000003"
            self.assertTrue(await counters.record_campaign_visit(
                "NAB123", "telegram", event_id,
                redis_factory=lambda: _return_client(client), now=now,
            ))
            self.assertFalse(await counters.record_campaign_visit(
                "NAB123", "telegram", event_id,
                redis_factory=lambda: _return_client(client), now=now,
            ))
            self.assertEqual(await client.hget(counter_key, "telegram"), "1")
            await client.delete(seen_key, counter_key)
            await client.sadd(seen_key, *[f"seed-{i}" for i in range(counters.MAX_EVENTS_PER_SOURCE_PER_DAY)])
            overflow_id = "00000000-0000-0000-0000-000000000004"
            self.assertFalse(await counters.record_campaign_visit(
                "NAB123", "telegram", overflow_id,
                redis_factory=lambda: _return_client(client), now=now,
            ))
            self.assertIsNone(await client.hget(counter_key, "telegram"))
            self.assertEqual(await client.scard(seen_key), counters.MAX_EVENTS_PER_SOURCE_PER_DAY)
            await client.set(rate_key, counters.MAX_VALIDATION_REQUESTS_PER_MINUTE)
            self.assertFalse(await counters.allow_campaign_validation(
                "NAB123", redis_factory=lambda: _return_client(client), now=now,
            ))
            await client.set(rate_key, 0)
            await client.set(ref_rate_key, counters.MAX_VALIDATION_REQUESTS_PER_REF_PER_MINUTE)
            self.assertFalse(await counters.allow_campaign_validation(
                "NAB123", redis_factory=lambda: _return_client(client), now=now,
            ))
        finally:
            await client.delete(seen_key, counter_key, rate_key, ref_rate_key)
            await client.aclose()


async def _return_client(client):
    return client


if __name__ == "__main__":
    unittest.main()
