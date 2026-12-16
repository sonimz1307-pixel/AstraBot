import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app.routers import web_workspace_api as workspace_api

import seedance_25_kie as kie


class Seedance25PromptLimitTests(unittest.TestCase):
    def test_provider_limit_cannot_be_raised_by_environment(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_default_limit_matches_kie_support_confirmation(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "",
                "SEEDANCE25_PROMPT_UI_MAX": "",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_max_chars())

    def test_lower_deployment_limit_is_preserved(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "18000",
                "SEEDANCE25_PROMPT_UI_MAX": "20000",
            },
        ):
            self.assertEqual(18000, kie.seedance25_prompt_max_chars())

    def test_utf16_length_counts_emoji_conservatively(self):
        self.assertEqual(1, kie.seedance25_prompt_length("я"))
        self.assertEqual(2, kie.seedance25_prompt_length("😀"))
        self.assertEqual(3, kie.seedance25_prompt_length("я😀"))

    def test_adapter_accepts_exact_limit_and_rejects_next_character(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, len(kie.validate_seedance25_prompt("x" * 20480)))
            self.assertEqual(20480, len(kie._clean_prompt("x" * 20480)))
            with self.assertRaises(kie.Seedance25KieError):
                kie.validate_seedance25_prompt("x" * 20481)
            with self.assertRaises(kie.Seedance25KieError):
                kie._clean_prompt("x" * 20481)

    def test_utf16_boundary_rejects_prompt_when_emoji_use_two_units(self):
        with patch.dict(
            os.environ,
            {
                "SEEDANCE25_PROMPT_MAX_CHARS": "30000",
                "SEEDANCE25_PROMPT_UI_MAX": "30000",
            },
        ):
            self.assertEqual(20480, kie.seedance25_prompt_length("😀" * 10240))
            with self.assertRaises(kie.Seedance25KieError):
                kie.validate_seedance25_prompt("😀" * 10241)


if __name__ == "__main__":
    unittest.main()


class _Seedance25GateRequest:
    async def form(self):
        return {
            "provider": "seedance25",
            "model": "seedance25-720p",
            "mode": "text_to_video",
            "prompt": "must remain blocked",
        }


class Seedance25WorkspaceLaunchGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_launch_is_rejected_before_billing_or_enqueue(self):
        self.assertFalse(workspace_api.SEEDANCE25_WORKSPACE_GENERATION_ENABLED)

        with (
            patch.object(workspace_api, "add_tokens") as debit,
            patch.object(workspace_api, "_workspace_video_charge_spec") as price,
            patch.object(workspace_api, "enqueue_job") as enqueue,
        ):
            with self.assertRaises(HTTPException) as raised:
                await workspace_api.workspace_video_run(
                    _Seedance25GateRequest(), {"telegram_user_id": 123}
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("Tokens were not charged", raised.exception.detail)
        debit.assert_not_called()
        price.assert_not_called()
        enqueue.assert_not_called()
