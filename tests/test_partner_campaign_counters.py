import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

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


if __name__ == "__main__":
    unittest.main()
