"""Fail-closed startup policy tests for the isolated HappyWan worker."""
import unittest

from happywan_config import happywan_worker_startup_allowed


class HappyWanWorkerStartupPolicyTests(unittest.TestCase):
    def _env(self, **overrides):
        values = {
            "HAPPYWAN_WORKER_ENABLED": "true",
            "HAPPYWAN_STAGING_MODE": "true",
            "REDIS_URL": "redis://127.0.0.1:6380/0",
        }
        values.update(overrides)
        return values

    def test_default_environment_keeps_worker_disabled(self):
        self.assertFalse(happywan_worker_startup_allowed({}))

    def test_worker_opt_in_without_staging_mode_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(HAPPYWAN_STAGING_MODE="false")))

    def test_staging_mode_with_remote_redis_is_rejected(self):
        self.assertFalse(
            happywan_worker_startup_allowed(
                self._env(REDIS_URL="rediss://production-redis.example.net:6379/0")
            )
        )

    def test_explicit_staging_opt_in_with_loopback_redis_is_allowed(self):
        self.assertTrue(happywan_worker_startup_allowed(self._env()))

    def test_missing_redis_url_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(REDIS_URL="")))

    def test_malformed_redis_url_is_rejected(self):
        self.assertFalse(happywan_worker_startup_allowed(self._env(REDIS_URL="redis://[::1")))


if __name__ == "__main__":
    unittest.main()
