import os
import unittest
from unittest.mock import AsyncMock, patch

from redis.exceptions import ResponseError

import worker_image26_staging as staging_worker


class FakeRedis:
    def __init__(self, *, entries=0, groups=None, missing_stream=False):
        self.entries = entries
        self.groups = groups or []
        self.missing_stream = missing_stream
        self.ping_count = 0
        self.xlen_keys = []
        self.xinfo_keys = []

    async def ping(self):
        self.ping_count += 1
        return True

    async def xlen(self, key):
        self.xlen_keys.append(key)
        return self.entries

    async def xinfo_groups(self, key):
        self.xinfo_keys.append(key)
        if self.missing_stream:
            raise ResponseError("no such key")
        return self.groups


class GPTImage26StagingWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_worker_connects_and_reports_queue_without_consuming(self):
        client = FakeRedis(entries=4, groups=[{"name": "group", "pending": 2}])
        runner = AsyncMock()
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "1"}):
            started = await staging_worker.start_consumer_if_enabled(client, runner)

        self.assertFalse(started)
        self.assertEqual(client.ping_count, 1)
        self.assertEqual(client.xlen_keys, ["astrabot:stream:workspace_gpt_image26"])
        self.assertEqual(client.xinfo_keys, ["astrabot:stream:workspace_gpt_image26"])
        runner.assert_not_awaited()

    async def test_worker_defaults_to_disabled_when_flag_is_missing(self):
        client = FakeRedis()
        runner = AsyncMock()
        with patch.dict(os.environ, {}, clear=True):
            started = await staging_worker.start_consumer_if_enabled(client, runner)
        self.assertFalse(started)
        runner.assert_not_awaited()

    async def test_explicit_enable_starts_only_injected_image26_runner(self):
        client = FakeRedis()
        runner = AsyncMock()
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "0"}):
            started = await staging_worker.start_consumer_if_enabled(client, runner)
        self.assertTrue(started)
        runner.assert_awaited_once()

    async def test_missing_stream_is_reported_as_empty_without_error(self):
        client = FakeRedis(missing_stream=True)
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "1"}):
            started = await staging_worker.start_consumer_if_enabled(client, AsyncMock())
        self.assertFalse(started)


if __name__ == "__main__":
    unittest.main()
