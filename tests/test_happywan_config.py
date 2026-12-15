"""Fail-closed HappyWan staging and Production environment policy tests."""
import unittest

from happywan_config import happywan_queue_redis_url_allowed, happywan_worker_startup_allowed


class HappyWanWorkerStartupPolicyTests(unittest.TestCase):
    def _staging_env(self, **overrides):
        values = {
            "HAPPYWAN_WORKER_ENABLED": "true",
            "HAPPYWAN_STAGING_MODE": "true",
            "HAPPYWAN_STAGING_CONFIRMATION": "I_CONFIRM_HAPPYWAN_STAGING_ONLY",
            "REDIS_URL": "redis://127.0.0.1:6380/0",
            "SUPABASE_URL": "https://nabex-supabase-stage.example.net",
            "HAPPYWAN_STAGING_SUPABASE_HOST": "nabex-supabase-stage.example.net",
            "SUPABASE_SERVICE_KEY": "test-stage-key",
            "KIE_API_TOKEN": "test-kie-token",
        }
        values.update(overrides)
        return values

    def _production_env(self, **overrides):
        values = {
            "HAPPYWAN_WORKER_ENABLED": "true",
            "HAPPYWAN_STAGING_MODE": "false",
            "HAPPYWAN_PRODUCTION_MODE": "true",
            "HAPPYWAN_PRODUCTION_CONFIRMATION": "I_CONFIRM_HAPPYWAN_PRODUCTION_ONLY",
            "REDIS_URL": "rediss://prod-redis.example.net:6379/0",
            "SUPABASE_URL": "https://nabex-production.example.net",
            "HAPPYWAN_PRODUCTION_SUPABASE_HOST": "nabex-production.example.net",
            "HAPPYWAN_PRODUCTION_REDIS_HOST": "prod-redis.example.net",
            "HAPPYWAN_STAGING_SUPABASE_HOST": "nabex-supabase-stage.example.net",
            "HAPPYWAN_STAGING_REDIS_HOST": "happywan-stage-redis.example.net",
            "SUPABASE_SERVICE_KEY": "test-production-key",
            "KIE_API_TOKEN": "test-kie-token",
        }
        values.update(overrides)
        return values

    def test_default_environment_keeps_worker_disabled(self):
        self.assertFalse(happywan_worker_startup_allowed({}))
        self.assertFalse(happywan_queue_redis_url_allowed({}))

    def test_worker_opt_in_without_explicit_environment_mode_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(HAPPYWAN_STAGING_MODE="false")
            )
        )

    def test_missing_staging_confirmation_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(HAPPYWAN_STAGING_CONFIRMATION="")
            )
        )

    def test_staging_supabase_host_mismatch_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(HAPPYWAN_STAGING_SUPABASE_HOST="production.example.net")
            )
        )

    def test_remote_redis_without_exact_staging_allowlist_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(REDIS_URL="rediss://stage-redis.example.net:6379/0")
            )
        )

    def test_remote_redis_with_exact_staging_allowlist_is_allowed(self):
        host = "stage-redis.example.net"
        self.assertTrue(
            happywan_worker_startup_allowed(
                self._staging_env(
                    REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_remote_redis_host_mismatch_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(
                    REDIS_URL="rediss://stage-redis.example.net:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST="another-redis.example.net",
                )
            )
        )

    def test_known_production_redis_is_rejected_even_if_staging_allowlisted(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(
                    REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_happywan_specific_remote_redis_uses_its_own_staging_allowlist(self):
        host = "happywan-stage.example.net"
        self.assertTrue(
            happywan_worker_startup_allowed(
                self._staging_env(
                    REDIS_URL="rediss://shared-staging.example.net:6379/0",
                    HAPPYWAN_REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_happywan_specific_production_redis_is_rejected_in_staging(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(
                    REDIS_URL="redis://127.0.0.1:6379/0",
                    HAPPYWAN_REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_staging_producer_rejects_production_redis_even_if_allowlisted(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        self.assertFalse(
            happywan_queue_redis_url_allowed(
                self._staging_env(
                    REDIS_URL="redis://127.0.0.1:6379/0",
                    HAPPYWAN_REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_explicit_staging_opt_in_with_loopback_redis_is_allowed(self):
        self.assertTrue(happywan_worker_startup_allowed(self._staging_env()))

    def test_missing_staging_service_key_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(SUPABASE_SERVICE_KEY="")
            )
        )

    def test_missing_kie_credentials_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(KIE_API_TOKEN="", KIE_API_KEY="", KIE_AI_API_KEY="")
            )
        )

    def test_missing_redis_url_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._staging_env(REDIS_URL="")))

    def test_malformed_redis_url_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._staging_env(REDIS_URL="redis://[::1")
            )
        )

    def test_production_worker_requires_exact_confirmation_and_allowlists(self):
        self.assertTrue(happywan_worker_startup_allowed(self._production_env()))

    def test_production_queue_producer_does_not_require_worker_flag(self):
        env = self._production_env(HAPPYWAN_WORKER_ENABLED="false")
        self.assertTrue(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_queue_producer_does_not_require_worker_only_credentials(self):
        env = self._production_env(
            HAPPYWAN_WORKER_ENABLED="false",
            SUPABASE_SERVICE_KEY="",
            KIE_API_TOKEN="",
        )
        self.assertTrue(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_staging_queue_producer_does_not_require_worker_only_credentials(self):
        env = self._staging_env(
            HAPPYWAN_WORKER_ENABLED="false",
            SUPABASE_SERVICE_KEY="",
            KIE_API_TOKEN="",
        )
        self.assertTrue(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_mode_without_confirmation_is_rejected(self):
        env = self._production_env(HAPPYWAN_PRODUCTION_CONFIRMATION="")
        self.assertFalse(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_supabase_host_mismatch_is_rejected(self):
        env = self._production_env(HAPPYWAN_PRODUCTION_SUPABASE_HOST="another.example.net")
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_redis_host_mismatch_is_rejected(self):
        env = self._production_env(HAPPYWAN_PRODUCTION_REDIS_HOST="another-redis.example.net")
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_rejects_dedicated_happywan_redis_override(self):
        env = self._production_env(HAPPYWAN_REDIS_URL="rediss://other-redis.example.net:6379/0")
        self.assertFalse(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_rejects_loopback_redis(self):
        env = self._production_env(
            REDIS_URL="redis://127.0.0.1:6379/0",
            HAPPYWAN_PRODUCTION_REDIS_HOST="127.0.0.1",
        )
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_rejects_staging_redis_host(self):
        host = "happywan-stage-redis.example.net"
        env = self._production_env(
            REDIS_URL=f"rediss://{host}:6379/0",
            HAPPYWAN_PRODUCTION_REDIS_HOST=host,
            HAPPYWAN_STAGING_REDIS_HOST=host,
        )
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_rejects_staging_supabase_host(self):
        host = "nabex-supabase-stage.example.net"
        env = self._production_env(
            SUPABASE_URL=f"https://{host}",
            HAPPYWAN_PRODUCTION_SUPABASE_HOST=host,
            HAPPYWAN_STAGING_SUPABASE_HOST=host,
        )
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_staging_and_production_modes_cannot_both_be_enabled(self):
        env = self._production_env(HAPPYWAN_STAGING_MODE="true")
        self.assertFalse(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_worker_requires_worker_opt_in(self):
        env = self._production_env(HAPPYWAN_WORKER_ENABLED="false")
        self.assertTrue(happywan_queue_redis_url_allowed(env))
        self.assertFalse(happywan_worker_startup_allowed(env))

    def test_production_accepts_supabase_service_role_key(self):
        env = self._production_env(SUPABASE_SERVICE_KEY="", SUPABASE_SERVICE_ROLE_KEY="test-role-key")
        self.assertTrue(happywan_worker_startup_allowed(env))


if __name__ == "__main__":
    unittest.main()
