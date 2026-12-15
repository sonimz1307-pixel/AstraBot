"""Fail-closed startup policy tests for the shared HappyWan staging worker."""
import unittest

from happywan_config import happywan_queue_redis_url_allowed, happywan_worker_startup_allowed


class HappyWanWorkerStartupPolicyTests(unittest.TestCase):
    def _env(self, **overrides):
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

    def test_default_environment_keeps_worker_disabled(self):
        self.assertFalse(happywan_worker_startup_allowed({}))

    def test_worker_opt_in_without_staging_mode_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(HAPPYWAN_STAGING_MODE="false")))

    def test_missing_staging_confirmation_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(HAPPYWAN_STAGING_CONFIRMATION="")))

    def test_supabase_host_mismatch_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(HAPPYWAN_STAGING_SUPABASE_HOST="production.example.net")
            )
        )

    def test_remote_redis_without_exact_staging_allowlist_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(REDIS_URL="rediss://stage-redis.example.net:6379/0")
            )
        )

    def test_remote_redis_with_exact_staging_allowlist_is_allowed(self):
        host = "stage-redis.example.net"
        self.assertTrue(
            happywan_worker_startup_allowed(
                self._env(
                    REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_remote_redis_host_mismatch_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(
                    REDIS_URL="rediss://stage-redis.example.net:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST="another-redis.example.net",
                )
            )
        )

    def test_known_production_redis_is_rejected_even_if_allowlisted(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(
                    REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_happywan_specific_remote_redis_uses_its_own_staging_allowlist(self):
        host = "happywan-stage.example.net"
        self.assertTrue(
            happywan_worker_startup_allowed(
                self._env(
                    REDIS_URL="rediss://shared-staging.example.net:6379/0",
                    HAPPYWAN_REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_happywan_specific_production_redis_is_rejected(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(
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
                self._env(
                    REDIS_URL="redis://127.0.0.1:6379/0",
                    HAPPYWAN_REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )
        )

    def test_production_mode_does_not_apply_staging_allowlist(self):
        self.assertTrue(
            happywan_queue_redis_url_allowed(
                self._env(
                    HAPPYWAN_STAGING_MODE="false",
                    REDIS_URL="rediss://red-d6hlu6tm5p6s73bm7910:6379/0",
                )
            )
        )

    def test_explicit_staging_opt_in_with_loopback_redis_is_allowed(self):
        self.assertTrue(happywan_worker_startup_allowed(self._env()))

    def test_missing_staging_service_key_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(SUPABASE_SERVICE_KEY="")))

    def test_missing_kie_credentials_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(KIE_API_TOKEN="", KIE_API_KEY="", KIE_AI_API_KEY="")
            )
        )

    def test_missing_redis_url_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(REDIS_URL="")))

    def test_malformed_redis_url_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(REDIS_URL="redis://[::1")))


if __name__ == "__main__":
    unittest.main()
