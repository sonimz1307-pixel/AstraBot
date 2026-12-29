import os
import unittest
from unittest.mock import AsyncMock, patch

import nano_banana_pro_new_kie as provider
import nano_banana_pro_toapis as toapis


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

    def test_4k_stays_at_two_tokens(self):
        self.assertEqual(provider.nano_banana_pro_new_cost("4K"), 2)
