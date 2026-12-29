import os
import sys
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

import httpx

import nano_banana_pro_new_kie as provider
import nano_banana_pro_toapis as toapis


class NanoBananaProReserve(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "app/services/nano_banana_pro_billing.py"
        spec = spec_from_file_location("nbp_test_billing", path)
        self.billing = module_from_spec(spec)
        with patch.dict(sys.modules, billing_db=Mock()):
            spec.loader.exec_module(self.billing)
        self.billing.billing_db.resolve_billing_user_id.return_value = 13
        self.rpc = self.billing.billing_db.supabase.rpc

    def test_lost_debit_response_reuses_the_same_reservation(self):
        execute = self.rpc.return_value.execute
        execute.side_effect = [httpx.ReadTimeout("response lost after commit"), Mock(data=False)]
        self.assertEqual(self.billing.reserve(6, "stable-request", "2K"), 13)
        request = call("nabex_nbp_charge", {
            "p_user_id": 13, "p_request_id": "stable-request", "p_resolution": "2K",
        })
        self.assertEqual(self.rpc.call_args_list, [request, request])

    def test_insufficient_balance_is_rejected_without_retry(self):
        self.rpc.return_value.execute.side_effect = RuntimeError("NBP_TOKEN_BALANCE_CHANGE_REJECTED")
        with self.assertRaises(self.billing.InsufficientNanoBananaProBalance):
            self.billing.reserve(6, "stable-request", "2K")
        self.rpc.assert_called_once()


class NanoBananaProPricing(unittest.IsolatedAsyncioTestCase):
    async def test_paid_pack_and_fractional_job_use_toapis_only(self):
        image = b"\x89PNG\r\n\x1a\n" + bytes(100)
        env = {"NANO_BANANA_PRO_NEW_PROVIDER": "toapis", "TOAPIS_NANO_BANANA_PRO_KEY": "test-only"}
        for size in ("1K", "2K"):
            with self.subTest(size=size), patch.dict(os.environ, env, clear=True), patch.object(
                toapis, "submit", new=AsyncMock(return_value="mock-task"),
            ) as submit, patch.object(
                toapis, "read_result", new=AsyncMock(return_value="https://example.invalid/mock.png"),
            ), patch.object(provider, "_download_bytes", new=AsyncMock(return_value=image)):
                self.assertEqual(await provider.handle_nano_banana_pro_new(
                    "test", resolution=size, output_format="png", require_toapis=True,
                ), (image, "png"))
                self.assertEqual(submit.await_args.args[3], size)

    async def test_paid_tariff_has_no_fallback_to_kie(self):
        for backend, extra in (
            ("kie", {}),
            ("toapis", {"output_format": "jpg"}),
            ("toapis", {"telegram_file_id": "test-file"}),
        ):
            with self.subTest(backend=backend, extra=extra), patch.dict(
                os.environ, {"NANO_BANANA_PRO_NEW_PROVIDER": backend}, clear=True,
            ), patch.object(provider, "_resolve_source_urls", new=AsyncMock()) as resolve:
                with self.assertRaisesRegex(provider.NanoBananaProNewError, "ToAPIs is required"):
                    await provider.handle_nano_banana_pro_new("test", require_toapis=True, **extra)
                resolve.assert_not_called()

    async def test_poll_timeout_does_not_resubmit_the_paid_job(self):
        image = b"\x89PNG\r\n\x1a\n" + bytes(100)
        env = {"NANO_BANANA_PRO_NEW_PROVIDER": "toapis", "TOAPIS_NANO_BANANA_PRO_KEY": "test-only"}
        result = AsyncMock(side_effect=[httpx.ReadTimeout("polling timeout"), "https://example.invalid/mock.png"])
        with patch.dict(os.environ, env, clear=True), patch.object(
            toapis, "submit", new=AsyncMock(return_value="same-task"),
        ) as submit, patch.object(toapis, "read_result", new=result), patch.object(
            provider, "_download_bytes", new=AsyncMock(return_value=image),
        ), patch.object(provider.asyncio, "sleep", new=AsyncMock()):
            self.assertEqual(await provider.handle_nano_banana_pro_new(
                "test", resolution="1K", require_toapis=True,
            ), (image, "png"))
        submit.assert_awaited_once()
        self.assertEqual([item.args[2] for item in result.await_args_list], ["same-task", "same-task"])

    def test_4k_stays_at_two_tokens(self):
        self.assertEqual(provider.nano_banana_pro_new_cost("4K"), 2)
