import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.datastructures import FormData

from app.routers import web_workspace_api


class FakeRequest:
    def __init__(self, fields):
        self.fields = fields

    async def form(self):
        return FormData(list(self.fields.items()))


class GPTImage26ApiContractTests(unittest.IsolatedAsyncioTestCase):
    def test_tariff_endpoint_reads_each_model_price_from_server_config(self):
        with patch.dict(os.environ, {
            "GPT_IMAGE_26_FLARE_TOKENS": "3",
            "GPT_IMAGE_26_SUNBURST_TOKENS": "7",
        }):
            result = web_workspace_api.workspace_image26_tariffs()
        self.assertEqual(result, {"tokens": {
            "gpt-image-2.6-flare": 3,
            "gpt-image-2.6-sunburst": 7,
        }})

    async def test_changed_expected_price_returns_409_before_charge_or_enqueue(self):
        fields = {
            "provider": "gpt_image_26",
            "model": "gpt-image-2.6-flare",
            "mode": "text_to_image",
            "prompt": "A test product image",
            "resolution": "1K",
            "expected_tokens": "1",
        }
        with patch.dict(os.environ, {"NABEX_STAGING_GENERATION_DISABLED": "0"}):
            with patch.object(web_workspace_api, "ensure_user_row") as ensure_user, \
                 patch.object(web_workspace_api, "get_balance", return_value=100), \
                 patch.object(web_workspace_api, "_workspace_image_cost", return_value=2), \
                 patch.object(web_workspace_api, "add_tokens") as add_tokens, \
                 patch.object(web_workspace_api, "_insert_workspace_image_generation") as insert_generation, \
                 patch.object(web_workspace_api, "enqueue_image26_job", new_callable=AsyncMock) as enqueue:
                with self.assertRaises(HTTPException) as raised:
                    await web_workspace_api.workspace_image_run(
                        FakeRequest(fields), {"telegram_user_id": 123}
                    )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("изменился", raised.exception.detail.lower())
        ensure_user.assert_called_once_with(123)
        add_tokens.assert_not_called()
        insert_generation.assert_not_called()
        enqueue.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
