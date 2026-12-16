import json
import unittest
from unittest.mock import patch

import chat_memory_redis


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value
        return True

    async def delete(self, key):
        self.data.pop(key, None)
        return 1

    async def eval(self, script, numkeys, lock_key, memory_key, owner, payload, ttl):
        if self.data.get(lock_key) != owner:
            return 0
        self.data[memory_key] = payload
        return 1


class TelegramChatMemoryIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_turn_id_is_appended_only_once(self):
        redis = FakeRedis()
        with patch.object(chat_memory_redis, "get_redis", return_value=redis):
            first = await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="hello", assistant_text="hi", turn_id="job-1"
            )
            second = await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="hello", assistant_text="hi", turn_id="job-1"
            )

        self.assertEqual(first["hist"], second["hist"])
        self.assertEqual(
            second["hist"],
            [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "hi"},
            ],
        )
        self.assertEqual(second["turn_ids"], ["job-1"])

    async def test_different_turn_ids_are_preserved(self):
        redis = FakeRedis()
        with patch.object(chat_memory_redis, "get_redis", return_value=redis):
            await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="first", assistant_text="one", turn_id="job-1"
            )
            memory = await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="second", assistant_text="two", turn_id="job-2"
            )

        self.assertEqual(len(memory["hist"]), 4)
        self.assertEqual(memory["turn_ids"], ["job-1", "job-2"])

    async def test_legacy_memory_without_turn_ids_remains_compatible(self):
        redis = FakeRedis()
        key = chat_memory_redis._tg_key(101, 202)
        redis.data[key] = '{"hist":[{"role":"user","content":"old"}],"pending":[],"summary":"s"}'
        with patch.object(chat_memory_redis, "get_redis", return_value=redis):
            memory = await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="new", assistant_text="reply", turn_id="job-new"
            )

        self.assertEqual(memory["hist"][0], {"role": "user", "content": "old"})
        self.assertEqual(memory["turn_ids"], ["job-new"])

    async def test_stale_lock_owner_cannot_overwrite_chat_memory(self):
        redis = FakeRedis()
        redis.data["chat-lock"] = "owner-a"
        with patch.object(chat_memory_redis, "get_redis", return_value=redis):
            await chat_memory_redis.add_tg_chat_turn(
                101, 202, user_text="first", assistant_text="one",
                turn_id="job-1", lock_key="chat-lock", lock_token="owner-a",
            )
            redis.data["chat-lock"] = "owner-b"
            with self.assertRaisesRegex(RuntimeError, "lock ownership lost"):
                await chat_memory_redis.add_tg_chat_turn(
                    101, 202, user_text="second", assistant_text="two",
                    turn_id="job-2", lock_key="chat-lock", lock_token="owner-a",
                )

        memory = chat_memory_redis._normalize_memory(
            json.loads(redis.data[chat_memory_redis._tg_key(101, 202)])
        )
        self.assertEqual(memory["turn_ids"], ["job-1"])
        self.assertEqual(len(memory["hist"]), 2)


if __name__ == "__main__":
    unittest.main()
