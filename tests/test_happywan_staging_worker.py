"""Environment validation tests for the shared HappyWan staging entrypoint."""
import unittest

from happywan_staging_worker import (
    _STAGING_CONFIRMATION,
    validate_staging_environment,
)


class HappyWanStagingEntrypointTests(unittest.TestCase):
    def _env(self, **overrides):
        values = {
            "HAPPYWAN_WORKER_ENABLED": "true",
            "HAPPYWAN_STAGING_MODE": "true",
            "REDIS_URL": "redis://127.0.0.1:6380/0",
            "SUPABASE_URL": "https://nabex-supabase-stage.example.net",
            "HAPPYWAN_STAGING_SUPABASE_HOST": "nabex-supabase-stage.example.net",
            "HAPPYWAN_STAGING_CONFIRMATION": _STAGING_CONFIRMATION,
            "SUPABASE_SERVICE_KEY": "test-stage-key",
            "KIE_API_TOKEN": "test-kie-token",
        }
        values.update(overrides)
        return values

    def test_explicit_isolated_staging_environment_is_accepted(self):
        validate_staging_environment(self._env())

    def test_remote_render_staging_redis_is_accepted_with_exact_host_allowlist(self):
        host = "nabex-stage-redis.example.net"
        validate_staging_environment(
            self._env(
                REDIS_URL=f"rediss://:{'test-password'}@{host}:6379/0",
                HAPPYWAN_STAGING_REDIS_HOST=host,
            )
        )

    def test_missing_staging_confirmation_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "confirmation"):
            validate_staging_environment(self._env(HAPPYWAN_STAGING_CONFIRMATION=""))

    def test_supabase_host_mismatch_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "exactly match"):
            validate_staging_environment(
                self._env(HAPPYWAN_STAGING_SUPABASE_HOST="production.example.net")
            )

    def test_remote_redis_without_allowlist_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "loopback REDIS_URL"):
            validate_staging_environment(
                self._env(REDIS_URL="rediss://production-redis.example.net:6379/0")
            )

    def test_known_production_redis_is_rejected_even_if_allowlisted(self):
        host = "red-d6hlu6tm5p6s73bm7910"
        with self.assertRaisesRegex(RuntimeError, "loopback REDIS_URL"):
            validate_staging_environment(
                self._env(
                    REDIS_URL=f"rediss://{host}:6379/0",
                    HAPPYWAN_STAGING_REDIS_HOST=host,
                )
            )

    def test_worker_must_be_explicitly_enabled(self):
        with self.assertRaisesRegex(RuntimeError, "HAPPYWAN_WORKER_ENABLED=true"):
            validate_staging_environment(self._env(HAPPYWAN_WORKER_ENABLED="false"))

    def test_staging_mode_must_be_explicit(self):
        with self.assertRaisesRegex(RuntimeError, "HAPPYWAN_STAGING_MODE=true"):
            validate_staging_environment(self._env(HAPPYWAN_STAGING_MODE="false"))

    def test_staging_service_key_is_required(self):
        with self.assertRaisesRegex(RuntimeError, "SUPABASE_SERVICE_KEY"):
            validate_staging_environment(self._env(SUPABASE_SERVICE_KEY=""))

    def test_kie_credentials_are_required(self):
        with self.assertRaisesRegex(RuntimeError, "KIE API credentials"):
            validate_staging_environment(
                self._env(KIE_API_TOKEN="", KIE_API_KEY="", KIE_AI_API_KEY="")
            )

    def test_malformed_supabase_url_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Invalid staging SUPABASE_URL"):
            validate_staging_environment(self._env(SUPABASE_URL="https://[broken"))


if __name__ == "__main__":
    unittest.main()
