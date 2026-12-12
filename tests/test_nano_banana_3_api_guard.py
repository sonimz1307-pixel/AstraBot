import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from starlette.datastructures import FormData
from app.routers import web_workspace_api as api


class FakeRequest:
    async def form(self):
        return FormData([("provider","nano_banana_3"),("model","nano-banana-3"),
                         ("prompt","test"),("mode","text_to_image"),("resolution","8K")])


class PreviewGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_post_cannot_bill_or_enqueue(self):
        with patch.dict("os.environ", {"NABEX_STAGING_GENERATION_DISABLED": "0"}), \
             patch.object(api, "ensure_user_row") as ensure, \
             patch.object(api, "add_tokens") as charge, \
             patch.object(api, "_insert_workspace_image_generation") as persist, \
             patch.object(api, "enqueue_job", new_callable=AsyncMock) as enqueue:
            with self.assertRaises(HTTPException) as raised:
                await api.workspace_image_run(FakeRequest(), {"telegram_user_id":123})
            self.assertEqual(raised.exception.status_code, 503)
            ensure.assert_not_called()
            charge.assert_not_called()
            persist.assert_not_called()
            enqueue.assert_not_awaited()
