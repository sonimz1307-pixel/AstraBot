from __future__ import annotations

import base64
import hashlib
import hmac
import unittest

from kling45_webhook import (
    KieWebhookVerificationError,
    extract_kie_webhook_task_id,
    verify_kie_webhook_signature,
)


class Kling45WebhookTests(unittest.TestCase):
    def signature(self, task_id="task-123", timestamp=1_800_000_000, secret="test-key"):
        digest = hmac.new(
            secret.encode(),
            f"{task_id}.{timestamp}".encode(),
            hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode()

    def test_accepts_valid_signature(self):
        self.assertTrue(verify_kie_webhook_signature(
            task_id="task-123",
            timestamp="1800000000",
            signature=self.signature(),
            secret="test-key",
            now=1_800_000_000,
        ))

    def test_rejects_modified_task_id(self):
        with self.assertRaises(KieWebhookVerificationError):
            verify_kie_webhook_signature(
                task_id="other-task",
                timestamp="1800000000",
                signature=self.signature(),
                secret="test-key",
                now=1_800_000_000,
            )

    def test_rejects_expired_or_replayed_timestamp(self):
        with self.assertRaisesRegex(KieWebhookVerificationError, "replay window"):
            verify_kie_webhook_signature(
                task_id="task-123",
                timestamp="1799999000",
                signature=self.signature(timestamp=1_799_999_000),
                secret="test-key",
                now=1_800_000_000,
                max_age_sec=300,
            )

    def test_rejects_missing_secret(self):
        with self.assertRaisesRegex(KieWebhookVerificationError, "not configured"):
            verify_kie_webhook_signature(
                task_id="task-123", timestamp="1800000000",
                signature=self.signature(), secret="", now=1_800_000_000,
            )

    def test_extracts_supported_task_id_shapes(self):
        self.assertEqual(extract_kie_webhook_task_id({"data": {"taskId": "a"}}), "a")
        self.assertEqual(extract_kie_webhook_task_id({"data": {"task_id": "b"}}), "b")
        self.assertEqual(extract_kie_webhook_task_id({"taskId": "c"}), "c")


if __name__ == "__main__":
    unittest.main()
