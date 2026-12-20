import unittest
from unittest.mock import patch

import worker_partner_refund_audit as worker


class PartnerRefundAuditWorkerTests(unittest.TestCase):
    def test_worker_is_opt_in_and_requires_token_mode(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(worker._enabled())
        with patch.dict("os.environ", {
            "PARTNER_REWARDS_MODE": "rub",
            "PARTNER_TOKEN_REFUND_AUDIT_ENABLED": "1",
        }, clear=True):
            self.assertFalse(worker._enabled())
        with patch.dict("os.environ", {
            "PARTNER_REWARDS_MODE": "tokens",
            "PARTNER_TOKEN_REFUND_AUDIT_ENABLED": "true",
        }, clear=True):
            self.assertTrue(worker._enabled())


if __name__ == "__main__":
    unittest.main()
