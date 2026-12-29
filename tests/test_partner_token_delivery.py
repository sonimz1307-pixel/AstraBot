import importlib.util
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from pathlib import Path

class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Mock()
        self.refresh = AsyncMock(return_value={
            "ok": True, "provider": "yookassa", "payment_id": "pay",
            "provider_status": "succeeded", "refund_detected": False,
            "refunded_amount_kop": 0,
        })
        evidence = types.ModuleType("app.services.partner_refund_evidence")
        evidence.refresh_yookassa_evidence = self.refresh
        evidence.refresh_tbank_evidence = AsyncMock()
        billing = types.ModuleType("billing_db")
        billing.supabase = self.db
        spec = importlib.util.spec_from_file_location("delivery_under_test",
            Path(__file__).resolve().parents[1] / "app/services/partner_token_delivery.py")
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"billing_db": billing,
                "app.services.partner_refund_evidence": evidence}):
            spec.loader.exec_module(self.module)
        self.event = "00000000-0000-4000-8000-000000000001"
        self.db.rpc.return_value.execute.side_effect = [
            types.SimpleNamespace(data={"status": "prepared", "event_id": self.event}),
            types.SimpleNamespace(data={"ok": True, "event_id": self.event}),
        ]

    async def test_disabled(self):
        with patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "rub"}):
            result = await self.module.deliver_token_reward("yookassa", "pay")
        self.assertEqual(result["status"], "disabled")
        self.db.rpc.assert_not_called()
        self.refresh.assert_not_awaited()

    async def test_success(self):
        with patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens", "PARTNER_TOKEN_DELIVERY_ENABLED": "1"}):
            result = await self.module.deliver_token_reward("yookassa", "pay")
        self.assertTrue(result["ok"])
        self.assertEqual(self.refresh.await_count, 2)
        self.assertEqual([c.args[0] for c in self.db.rpc.call_args_list],
            ["nabex_prepare_partner_token_purchase", "nabex_credit_verified_partner_purchase"])

    async def test_refund_between_checks(self):
        good = self.refresh.return_value
        self.refresh.side_effect = [good, dict(good, refund_detected=True)]
        with patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens", "PARTNER_TOKEN_DELIVERY_ENABLED": "1"}):
            with self.assertRaises(RuntimeError):
                await self.module.deliver_token_reward("yookassa", "pay")
        self.assertEqual(self.db.rpc.call_count, 1)

    async def test_tbank_without_referral_completes_without_credit(self):
        self.module.refresh_tbank_evidence.return_value = dict(
            self.refresh.return_value, provider="tbank", provider_status="CONFIRMED"
        )
        self.db.rpc.return_value.execute.side_effect = [
            types.SimpleNamespace(data={"status": "skipped", "reason": "no_referral"}),
        ]
        with patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens", "PARTNER_TOKEN_DELIVERY_ENABLED": "1"}):
            result = await self.module.deliver_token_reward("tbank", "pay", order_id=self.event)
        self.assertEqual(result, {"ok": True, "status": "skipped", "reason": "no_referral"})
        self.db.rpc.assert_called_once_with(
            "nabex_prepare_partner_token_purchase", {"p_provider": "tbank", "p_payment_id": "pay"}
        )

    async def test_ambiguous_tbank_referral_still_requires_review(self):
        self.module.refresh_tbank_evidence.return_value = dict(
            self.refresh.return_value, provider="tbank", provider_status="CONFIRMED"
        )
        self.db.rpc.return_value.execute.side_effect = [
            types.SimpleNamespace(data={"status": "review_required", "reason": "referral_not_unique"}),
        ]
        with patch.dict(os.environ, {"PARTNER_REWARDS_MODE": "tokens", "PARTNER_TOKEN_DELIVERY_ENABLED": "1"}):
            result = await self.module.deliver_token_reward("tbank", "pay", order_id=self.event)
        self.assertEqual(result, {"ok": False, "status": "review_required"})
        self.assertEqual(self.db.rpc.call_count, 1)
