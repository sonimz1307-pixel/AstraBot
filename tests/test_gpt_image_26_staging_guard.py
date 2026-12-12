import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.datastructures import FormData

from app.routers import web_workspace_api


class FakeRequest:
    def __init__(self, provider):
        self.provider = provider

    async def form(self):
        return FormData([("provider", self.provider)])


class GPTImage26StagingGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_staging_blocks_image_run_before_billing_or_queue(self):
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "1"}):
            with patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
                 patch.object(web_workspace_api, "add_tokens") as add_tokens, \
                 patch.object(web_workspace_api, "enqueue_image26_job", new_callable=AsyncMock) as enqueue:
                for provider in ("gpt_image_26", "nano_banana"):
                    with self.subTest(provider=provider):
                        with self.assertRaises(HTTPException) as raised:
                            await web_workspace_api.workspace_image_run(
                                FakeRequest(provider), {"telegram_user_id": 123}
                            )
                        self.assertEqual(raised.exception.status_code, 503)
                        self.assertIn("disabled", raised.exception.detail.lower())

                ensure_user.assert_not_called()
                add_tokens.assert_not_called()
                enqueue.assert_not_awaited()

    async def test_disabled_flag_off_does_not_activate_staging_latch(self):
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "0"}):
            with self.assertRaises(HTTPException) as raised:
                await web_workspace_api.workspace_image_run(
                    FakeRequest("gpt_image_26"), {"telegram_user_id": 123}
                )
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(raised.exception.detail, "Missing model")


if __name__ == "__main__":
    unittest.main()
