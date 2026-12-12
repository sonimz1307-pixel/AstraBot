import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from starlette.datastructures import FormData
from app.routers import web_workspace_api as api


class FakeRequest:
    async def form(self):
        return FormData([("provider","nano_banana_3"),("model","nano-banana-3"),
                         ("prompt","test"),("mode","text_to_image"),("resolution","8K")])


class TariffGateTests(unittest.TestCase):
    def test_tariff_endpoint_requires_both_flags_and_staging_kill_switch_wins(self):
        env = {
            "NABEX_NB3_TOKENS_1K": "2",
            "NABEX_NB3_TOKENS_2K": "3",
            "NABEX_NB3_TOKENS_4K": "5",
            "NABEX_NB3_TOKENS_8K": "9",
        }
        with patch.dict("os.environ", env, clear=True):
            self.assertFalse(api.workspace_nb3_tariffs()["generation_enabled"])
        enabled = {
            **env,
            "NABEX_NB3_GENERATION_ENABLED": "1",
            "NABEX_NB3_WORKER_ENABLED": "1",
        }
        with patch.dict("os.environ", enabled, clear=True):
            self.assertTrue(api.workspace_nb3_tariffs()["generation_enabled"])
        with patch.dict("os.environ", {**enabled, "NABEX_STAGING_GENERATION_DISABLED": "1"}, clear=True):
            self.assertFalse(api.workspace_nb3_tariffs()["generation_enabled"])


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
