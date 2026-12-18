import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.services.telegram_generation_index import (
    record_confirmed_music_job,
    record_confirmed_voice_job,
)


class FakeRedis:
    def __init__(self):
        self.eval = AsyncMock(return_value=1)


class TelegramMusicVoiceIndexTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = FakeRedis()
        self.get_redis = patch(
            "app.services.telegram_generation_index.get_redis",
            new=AsyncMock(return_value=self.redis),
        )
        self.get_redis.start()
        self.addCleanup(self.get_redis.stop)

    async def test_suno_submission_is_indexed_after_acceptance(self):
        job_id = uuid4().hex
        await record_confirmed_music_job(101, 101, {
            "job_id": job_id, "type": "music_suno", "ai": "suno",
            "chat_id": 101, "user_id": 101,
        })
        args = self.redis.eval.await_args.args
        self.assertIn("music:suno:" + job_id, args)
        self.assertEqual(args[4], 7 * 86400)
        self.assertEqual(args[5], 30)

    async def test_udio_submission_is_indexed(self):
        job_id = uuid4().hex
        await record_confirmed_music_job(101, 101, {
            "job_id": job_id, "type": "music_piapi", "ai": "udio",
            "chat_id": 101, "user_id": 101,
        })
        self.assertIn("music:udio:" + job_id, self.redis.eval.await_args.args)

    async def test_voice_submission_uses_owner_scoped_identifier(self):
        job_id = "tg_tts:101:" + uuid4().hex
        await record_confirmed_voice_job(101, 101, {
            "job_id": job_id, "type": "tg_tts", "kind": "tg_tts_run",
            "chat_id": 101, "user_id": 101,
        })
        self.assertIn("voice:elevenlabs:" + job_id.rsplit(":", 1)[1],
                      self.redis.eval.await_args.args)

    async def test_wrong_owner_is_rejected_without_redis_write(self):
        with self.assertRaises(ValueError):
            await record_confirmed_music_job(101, 202, {
                "job_id": uuid4().hex, "type": "music_suno", "ai": "suno",
                "chat_id": 101, "user_id": 202,
            })
        self.redis.eval.assert_not_awaited()

    async def test_unexpected_job_type_and_malformed_voice_id_rejected(self):
        with self.assertRaises(ValueError):
            await record_confirmed_music_job(101, 101, {
                "job_id": uuid4().hex, "type": "unknown", "ai": "suno",
                "chat_id": 101, "user_id": 101,
            })
        with self.assertRaises(ValueError):
            await record_confirmed_voice_job(101, 101, {
                "job_id": "tg_tts:202:" + uuid4().hex, "type": "tg_tts",
                "kind": "tg_tts_run", "chat_id": 101, "user_id": 101,
            })
        self.redis.eval.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
