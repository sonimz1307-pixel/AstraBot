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
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_STAGING_REDIS_HOST": "happywan-staging.example.net",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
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

    async def test_reliable_happywan_enqueue_uses_dedicated_client(self):
        class QueueRedis(_FakeRedisClient):
            def __init__(self):
                super().__init__()
                self.groups = []
                self.scripts = []

            async def xgroup_create(self, *args, **kwargs):
                self.groups.append((args, kwargs))

            async def eval(self, *args, **kwargs):
                self.scripts.append((args, kwargs))
                return 1

        shared = QueueRedis()
        happywan = QueueRedis()
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "rediss://shared-staging.example.net:6379/0",
                "HAPPYWAN_REDIS_URL": "rediss://happywan-staging.example.net:6379/0",
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_STAGING_REDIS_HOST": "happywan-staging.example.net",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
            },
        ):
            with patch.object(queue_redis.redis, "from_url", side_effect=[happywan, shared]):
                await queue_redis.enqueue_reliable_job(
                    {"job_id": "isolated-test-job"}, "happywan", dedupe_ttl_sec=0
                )
                await queue_redis.enqueue_reliable_job(
                    {"job_id": "shared-test-job"}, "workspace_media", dedupe_ttl_sec=0
                )

        self.assertEqual(len(happywan.groups), 1)
        self.assertEqual(len(happywan.scripts), 1)
        self.assertEqual(len(shared.groups), 1)
        self.assertEqual(len(shared.scripts), 1)

    async def test_staging_mode_refuses_production_redis_before_connecting(self):
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "redis://127.0.0.1:6380/0",
                "HAPPYWAN_REDIS_URL": "rediss://red-d6hlu6tm5p6s73bm7910:6379/0",
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_STAGING_REDIS_HOST": "red-d6hlu6tm5p6s73bm7910",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
            },
        ):
            with patch.object(queue_redis.redis, "from_url") as factory:
                with self.assertRaisesRegex(RuntimeError, "not allowlisted"):
                    await queue_redis.get_redis("happywan")
                factory.assert_not_called()

    async def test_happywan_queue_falls_back_to_shared_url_when_dedicated_url_is_absent(self):
        shared = _FakeRedisClient()
        with patch.dict(
            os.environ,
            {
                "REDIS_URL": "redis://shared-staging.example.net:6379/0",
                "HAPPYWAN_REDIS_URL": "",
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_STAGING_REDIS_HOST": "shared-staging.example.net",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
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
                "HAPPYWAN_STAGING_MODE": "true",
                "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
                "HAPPYWAN_STAGING_REDIS_HOST": "happywan-staging.example.net",
                "SUPABASE_URL": "https://stage.example.net",
                "HAPPYWAN_STAGING_SUPABASE_HOST": "stage.example.net",
                "SUPABASE_SERVICE_KEY": "test-stage-key",
                "KIE_API_TOKEN": "test-kie-token",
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
