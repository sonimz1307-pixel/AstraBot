import unittest

from safe_errors import REDACTED, redact_secrets


class SensitiveQueryRedactionTests(unittest.TestCase):
    def test_redacts_postgrest_user_identifier_filters(self):
        value = (
            "GET https://storage.example/rest/v1/bot_user_state"
            "?select=state%2Cpayload&telegram_user_id=eq.123456789&limit=1"
        )
        result = redact_secrets(value)
        self.assertNotIn("123456789", result)
        self.assertIn("telegram_user_id=" + REDACTED, result)
        self.assertIn("select=state%2Cpayload", result)
        self.assertIn("limit=1", result)

    def test_redacts_common_identity_and_credential_parameters(self):
        value = (
            "https://example.test/path?user_id=42&email=a%40b.test"
            "&access_token=secret-value&limit=5"
        )
        result = redact_secrets(value)
        for secret in ("42", "a%40b.test", "secret-value"):
            self.assertNotIn(secret, result)
        self.assertIn("limit=5", result)

    def test_redacts_camel_case_and_hyphenated_identity_keys(self):
        value = (
            "https://example.test/events?telegramUserId=987654"
            "&phoneNumber=%2B79990000000&session-id=abc123&limit=2"
        )
        result = redact_secrets(value)
        for secret in ("987654", "%2B79990000000", "abc123"):
            self.assertNotIn(secret, result)
        self.assertIn("limit=2", result)

    def test_preserves_non_sensitive_query_values(self):
        value = "https://example.test/items?select=id&limit=10&order=created_at.desc"
        self.assertEqual(redact_secrets(value), value)


if __name__ == "__main__":
    unittest.main()
