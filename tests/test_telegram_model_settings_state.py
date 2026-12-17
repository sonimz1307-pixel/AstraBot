"""Model settings validation and isolated Redis revision tests."""
import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from redis.asyncio import Redis

import telegram_model_settings_state as state


class SettingsValidationTests(unittest.TestCase):
    def test_only_allowlisted_settings_survive(self):
        value = state.snapshot_settings({
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9", "prompt": "private", "refs": [b"private"]},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
            "balance": 20, "seedance_settings": {"prompt": "private"},
            "mode": "nano_banana_3_i2i",
        })
        self.assertEqual(value, {
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9"},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
        })

    def test_invalid_values_rejected(self):
        for settings in (
            {"resolution": "unknown"},
            {"resolution": b"4K"},
            {"aspect_ratio": ["auto"]},
            {"background": "transparent", "output_format": "jpeg"},
        ):
            with self.assertRaises(state.InvalidSettings):
                state.snapshot_settings({"nano_banana_3_settings": settings})

    def test_private_chat_identity_required(self):
        for chat, user in ((-100, 1), (2, 1), (True, 1), (0, 0), ("1", 1)):
            with self.assertRaises(state.InvalidSettings):
                state.settings_key(chat, user)

    def test_unsupported_version_and_unexpected_fields_rejected(self):
        for raw in ('{"version":2,"revision":"00000000000000000000000000000000","settings":{}}',
                    '{"version":1,"revision":"00000000000000000000000000000000","settings":{"private":"x"}}',
                    '{"version":true,"revision":"00000000000000000000000000000000","settings":{}}',
                    "invalid json", " " * 2049):
            with self.assertRaises(state.InvalidSettings):
                state._decode(raw)


@unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "disposable Redis required")
class SettingsRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["NABEX_TEST_REDIS_URL"]
        parsed = urlsplit(url)
        if parsed.scheme != "redis" or parsed.hostname not in ("127.0.0.1", "localhost") or parsed.path != "/15":
            self.fail("Tests require disposable loopback Redis database 15")
        self.redis = Redis.from_url(url, decode_responses=True)
        self.user = int(uuid4().hex[:12], 16) + 1
        self.other = self.user + 1
        self.key = state.settings_key(self.user, self.user)
        self.other_key = state.settings_key(self.other, self.other)
        patcher = patch.object(state, "get_redis", new=AsyncMock(return_value=self.redis))
        patcher.start()
        self.addCleanup(patcher.stop)

        async def cleanup():
            try:
                await self.redis.delete(self.key, self.other_key)
            finally:
                await self.redis.aclose()

        self.addAsyncCleanup(cleanup)
        self.assertTrue(await self.redis.ping())

    async def save(self, resolution, revision):
        return await state.save_settings(self.user, self.user, {
            "nano_banana_3_settings": {"resolution": resolution},
        }, expected_revision=revision)

    async def test_roundtrip_ttl_and_separate_users(self):
        self.assertIsNone(await state.load_settings(self.user, self.user))
        record = await self.save("4K", None)
        self.assertEqual(await state.load_settings(self.user, self.user), record)
        self.assertIsNone(await state.load_settings(self.other, self.other))
        self.assertGreater(await self.redis.ttl(self.key), 0)
        self.assertLessEqual(await self.redis.ttl(self.key), state.TTL_SECONDS)

    async def test_fresh_client_restores_both_models(self):
        # A new Redis connection simulates loss of process-local client state.
        settings = {
            "nano_banana_3_settings": {"resolution": "4K", "aspect_ratio": "16:9"},
            "gpt_image_26_settings": {"quality": "high", "output_format": "png"},
        }
        original = await state.save_settings(
            self.user, self.user, settings, expected_revision=None,
        )
        fresh = Redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        try:
            with patch.object(state, "get_redis", new=AsyncMock(return_value=fresh)):
                restored = await state.load_settings(self.user, self.user)
                self.assertEqual(restored, original)
                self.assertEqual(restored["settings"], settings)
                self.assertIsNone(await state.load_settings(self.other, self.other))
                updated = {
                    **restored["settings"],
                    "gpt_image_26_settings": {"quality": "high", "output_format": "jpeg"},
                }
                saved = await state.save_settings(
                    self.user, self.user, updated, expected_revision=restored["revision"],
                )
                self.assertEqual(saved["settings"]["nano_banana_3_settings"],
                                 settings["nano_banana_3_settings"])
                self.assertEqual(await state.load_settings(self.user, self.user), saved)
        finally:
            await fresh.aclose()
        self.assertEqual(await state.load_settings(self.user, self.user), saved)

    async def test_reset_restores_empty_record_on_new_connection(self):
        original = await self.save("4K", None)
        reset = await state.reset_settings(
            self.user, self.user, expected_revision=original["revision"],
        )
        fresh = Redis.from_url(os.environ["NABEX_TEST_REDIS_URL"], decode_responses=True)
        try:
            with patch.object(state, "get_redis", new=AsyncMock(return_value=fresh)):
                self.assertEqual(await state.load_settings(self.user, self.user), reset)
                self.assertEqual(reset["settings"], {})
                with self.assertRaises(state.SettingsConflict):
                    await self.save("8K", original["revision"])
        finally:
            await fresh.aclose()

    async def test_concurrent_writers_only_one_wins(self):
        initial = await self.save("1K", None)
        result = await asyncio.gather(
            self.save("2K", initial["revision"]),
            self.save("4K", initial["revision"]),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(x, state.SettingsConflict) for x in result), 1)
        winner = next(x for x in result if isinstance(x, dict))
        self.assertEqual(await state.load_settings(self.user, self.user), winner)

    async def test_reset_prevents_stale_writer(self):
        initial = await self.save("1K", None)
        reset = await state.reset_settings(self.user, self.user, expected_revision=initial["revision"])
        self.assertEqual(reset["settings"], {})
        with self.assertRaises(state.SettingsConflict):
            await self.save("8K", initial["revision"])
        self.assertEqual(await state.load_settings(self.user, self.user), reset)

    async def test_expired_record_cannot_be_resurrected_by_old_revision(self):
        initial = await self.save("1K", None)
        await self.redis.delete(self.key)
        with self.assertRaises(state.SettingsConflict):
            await self.save("4K", initial["revision"])
        self.assertIsNone(await state.load_settings(self.user, self.user))

    async def test_corrupt_storage_is_not_treated_as_empty(self):
        await self.redis.set(self.key, "invalid")
        with self.assertRaises(state.InvalidSettings):
            await state.load_settings(self.user, self.user)
        with self.assertRaises(state.InvalidSettings):
            await self.save("1K", None)
        self.assertEqual(await self.redis.get(self.key), "invalid")

    async def test_redis_failure_propagates(self):
        with patch.object(state, "get_redis", new=AsyncMock(side_effect=RuntimeError("unavailable"))):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                await state.load_settings(self.user, self.user)


if __name__ == "__main__":
    unittest.main()
