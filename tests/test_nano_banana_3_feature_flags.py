import unittest

from nano_banana_3_feature_flags import generation_enabled, worker_enabled


class NanoBanana3FeatureFlagTests(unittest.TestCase):
    def test_default_is_disabled(self):
        self.assertFalse(generation_enabled({}))
        self.assertFalse(worker_enabled({}))

    def test_requires_both_explicit_opt_ins(self):
        api_only = {"NABEX_NB3_GENERATION_ENABLED": "1"}
        worker_only = {"NABEX_NB3_WORKER_ENABLED": "1"}
        both = {
            "NABEX_NB3_GENERATION_ENABLED": "true",
            "NABEX_NB3_WORKER_ENABLED": "yes",
            "KIE_API_TOKEN": "configured",
            "REDIS_URL": "redis://localhost/15",
            "SUPABASE_URL": "https://db.example.invalid",
            "SUPABASE_SERVICE_ROLE_KEY": "configured",
        }
        self.assertFalse(generation_enabled(api_only))
        self.assertFalse(worker_enabled(api_only))
        self.assertFalse(generation_enabled(worker_only))
        self.assertFalse(worker_enabled(worker_only))
        self.assertTrue(generation_enabled(both))
        self.assertTrue(worker_enabled(both))
        missing_provider_secret = {key:value for key,value in both.items() if key != "KIE_API_TOKEN"}
        self.assertTrue(generation_enabled(missing_provider_secret))
        self.assertFalse(worker_enabled(missing_provider_secret))

    def test_staging_kill_switch_overrides_both_opt_ins(self):
        env = {
            "NABEX_NB3_GENERATION_ENABLED": "1",
            "NABEX_NB3_WORKER_ENABLED": "1",
            "NABEX_STAGING_GENERATION_DISABLED": "on",
        }
        self.assertFalse(generation_enabled(env))
        self.assertFalse(worker_enabled(env))


if __name__ == "__main__":
    unittest.main()
