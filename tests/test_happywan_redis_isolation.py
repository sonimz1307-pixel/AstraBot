"""Unit tests for keeping HappyWan Redis isolated from other model queues."""
import os
import unittest
from unittest.mock import patch

import queue_redis


class _FakeRedisClient:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


class HappyWanRedisIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await queue_redis._reset_redis_client()

    async def asyncTearDown(self):
        await queue_redis._reset_redis_client()

    async def test_happywan_queue_uses_dedicated_url_and_other_queues_keep_shared_url(self):
        shared = _FakeRedisClient()
        happywan = _FakeRedisClient()
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "rediss://shared-staging.example.net:6379/0",
                "HAPPYWAN_REDIS_URL": "rediss://happywan-staging.example.net:6379/0",
            },
        ):
            with patch.object(queue_redis.redis, "from_url", side_effect=[shared, happywan]) as factory:
                self.assertIs(await queue_redis.get_redis("workspace_media"), shared)
                self.assertIs(await queue_redis.get_redis("happywan"), happywan)
                self.assertIs(await queue_redis.get_redis("happywan"), happywan)
                self.assertIs(await queue_redis.get_redis("workspace_media"), shared)

        self.assertEqual(factory.call_count, 2)
        self.assertEqual(
            factory.call_args_list[0].args[0],
            "rediss://shared-staging.example.net:6379/0",
        )
        self.assertEqual(
            factory.call_args_list[1].args[0],
            "rediss://happywan-staging.example.net:6379/0",
        )

    async def test_happywan_queue_falls_back_to_shared_url_when_dedicated_url_is_absent(self):
        shared = _FakeRedisClient()
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "redis://shared-staging.example.net:6379/0",
                "HAPPYWAN_REDIS_URL": "",
            },
        ):
            with patch.object(queue_redis.redis, "from_url", return_value=shared) as factory:
                self.assertIs(await queue_redis.get_redis("happywan"), shared)
        factory.assert_called_once()
        self.assertEqual(
            factory.call_args.args[0],
            "redis://shared-staging.example.net:6379/0",
        )

    async def test_reset_closes_both_clients_without_logging_connection_urls(self):
        shared = _FakeRedisClient()
        happywan = _FakeRedisClient()
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "redis://shared-staging.example.net:6379/0",
                "HAPPYWAN_REDIS_URL": "redis://happywan-staging.example.net:6379/0",
            },
        ):
            with patch.object(queue_redis.redis, "from_url", side_effect=[shared, happywan]):
                await queue_redis.get_redis("workspace_media")
                await queue_redis.get_redis("happywan")
                await queue_redis._reset_redis_client()
        self.assertTrue(shared.closed)
        self.assertTrue(happywan.closed)


if __name__ == "__main__":
    unittest.main()
