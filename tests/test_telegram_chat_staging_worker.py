import unittest
from types import SimpleNamespace

from telegram_chat_staging_worker import (
    STAGING_QUEUE_PREFIX,
    build_queue_specs,
    validate_staging_environment,
)


class TelegramChatStagingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "REDIS_URL": "redis://:fixture-secret@redis-stage.internal:6379/0",
            "NABEX_STAGING_REDIS_HOST": "redis-stage.internal",
            "SUPABASE_URL": "https://supabase-stage.example.test",
            "CHAT_SUPABASE_FALLBACK_URL": "https://supabase-stage.example.test",
            "NABEX_STAGING_SUPABASE_HOST": "supabase-stage.example.test",
            "TG_CHAT_OPENAI_QUEUE_NAME": f"{STAGING_QUEUE_PREFIX}openai",
            "TG_CHAT_CLAUDE_QUEUE_NAME": f"{STAGING_QUEUE_PREFIX}claude",
            "TG_CHAT_FABLE_QUEUE_NAME": f"{STAGING_QUEUE_PREFIX}fable",
        }

    def test_accepts_only_explicit_staging_hosts_and_unique_queues(self):
        self.assertEqual(
            validate_staging_environment(self.env),
            {
                "openai": f"{STAGING_QUEUE_PREFIX}openai",
                "claude": f"{STAGING_QUEUE_PREFIX}claude",
                "fable": f"{STAGING_QUEUE_PREFIX}fable",
            },
        )

    def test_rejects_missing_or_production_redis_host(self):
        for host in ("", "astrabot-queue.internal"):
            with self.subTest(host=host):
                env = {**self.env, "NABEX_STAGING_REDIS_HOST": host}
                with self.assertRaisesRegex(RuntimeError, "REDIS_URL"):
                    validate_staging_environment(env)

    def test_rejects_missing_or_production_supabase_host(self):
        for host in ("", "supabase-production.example.test"):
            with self.subTest(host=host):
                env = {**self.env, "NABEX_STAGING_SUPABASE_HOST": host}
                with self.assertRaisesRegex(RuntimeError, "SUPABASE_URL"):
                    validate_staging_environment(env)

    def test_rejects_production_supabase_fallback(self):
        env = {
            **self.env,
            "CHAT_SUPABASE_FALLBACK_URL": "https://supabase-production.example.test",
        }
        with self.assertRaisesRegex(RuntimeError, "CHAT_SUPABASE_FALLBACK_URL"):
            validate_staging_environment(env)

    def test_rejects_default_or_non_staging_queue_names(self):
        env = {**self.env, "TG_CHAT_OPENAI_QUEUE_NAME": "tg_chat_openai"}
        with self.assertRaisesRegex(RuntimeError, "TG_CHAT_OPENAI_QUEUE_NAME"):
            validate_staging_environment(env)

    def test_rejects_duplicate_staging_queue_names(self):
        env = {
            **self.env,
            "TG_CHAT_CLAUDE_QUEUE_NAME": self.env["TG_CHAT_OPENAI_QUEUE_NAME"],
        }
        with self.assertRaisesRegex(RuntimeError, "unique"):
            validate_staging_environment(env)

    def test_builds_only_telegram_ai_chat_reliable_queues(self):
        worker = SimpleNamespace(
            TG_CHAT_OPENAI_QUEUE_NAME=f"{STAGING_QUEUE_PREFIX}openai",
            TG_CHAT_OPENAI_CONCURRENCY=3,
            TG_CHAT_CLAUDE_QUEUE_NAME=f"{STAGING_QUEUE_PREFIX}claude",
            TG_CHAT_CLAUDE_CONCURRENCY=2,
            TG_CHAT_FABLE_QUEUE_NAME=f"{STAGING_QUEUE_PREFIX}fable",
            TG_CHAT_FABLE_CONCURRENCY=3,
            WORKSPACE_CHAT_OPENAI_QUEUE_NAME="workspace_chat_openai",
            PARTNER_EVENTS_QUEUE_NAME="partner_events",
            TG_BROADCAST_QUEUE_NAME="tg_broadcast",
        )
        self.assertEqual(
            build_queue_specs(worker),
            [
                (f"{STAGING_QUEUE_PREFIX}openai", 3),
                (f"{STAGING_QUEUE_PREFIX}claude", 2),
                (f"{STAGING_QUEUE_PREFIX}fable", 3),
            ],
        )


if __name__ == "__main__":
    unittest.main()
