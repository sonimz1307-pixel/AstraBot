import unittest

from telegram_update_metrics import (
    format_webhook_enqueue_timing,
    format_worker_update_timing,
    telegram_update_kind,
)


class TelegramUpdateMetricsTests(unittest.TestCase):
    def test_message_categories_are_low_cardinality(self):
        self.assertEqual(
            telegram_update_kind({"message": {"text": "private prompt"}}),
            "message_text",
        )
        self.assertEqual(
            telegram_update_kind({"message": {"photo": [{"file_id": "secret"}]}}),
            "message_photo",
        )
        self.assertEqual(
            telegram_update_kind({"callback_query": {"data": "private:callback"}}),
            "callback_query",
        )

    def test_non_message_update_types_are_classified(self):
        self.assertEqual(telegram_update_kind({"pre_checkout_query": {}}), "pre_checkout_query")
        self.assertEqual(telegram_update_kind({"inline_query": {}}), "inline_query")
        self.assertEqual(telegram_update_kind({"other": {}}), "unknown")
        self.assertEqual(telegram_update_kind(None), "invalid")

    def test_webhook_timing_never_contains_user_ids_or_message_content(self):
        update = {
            "update_id": 123456789,
            "message": {
                "from": {"id": 987654321},
                "text": "private customer prompt",
            },
        }
        line = format_webhook_enqueue_timing(update, 12.6, "success")
        self.assertIn("type=message_text", line)
        self.assertIn("enqueue_ms=13", line)
        self.assertNotIn("123456789", line)
        self.assertNotIn("987654321", line)
        self.assertNotIn("private customer prompt", line)

    def test_worker_timing_is_safe_and_formats_missing_stages(self):
        line = format_worker_update_timing(
            update_kind="message_text",
            received_age_ms=1234,
            handler_ms=2345,
            finalize_ms=None,
            total_ms=2400,
            attempt=2,
            outcome="retry",
            age_slow=True,
        )
        self.assertIn("type=message_text", line)
        self.assertIn("age_ms=1234", line)
        self.assertIn("handler_ms=2345", line)
        self.assertIn("finalize_ms=na", line)
        self.assertIn("attempt=2", line)
        self.assertIn("outcome=retry", line)
        self.assertIn("age_slow=1", line)
        self.assertNotIn("user_id", line)
        self.assertNotIn("update_id", line)


if __name__ == "__main__":
    unittest.main()
