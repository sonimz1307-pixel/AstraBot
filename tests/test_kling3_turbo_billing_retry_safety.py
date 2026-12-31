from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import kling3_turbo_telegram_handler as handler


class Kling3TurboBillingRetrySafetyTests(unittest.IsolatedAsyncioTestCase):
    def _state(self):
        return {
            "mode": "kling3_turbo_wait_prompt",
            "kling3_turbo_settings": {
                "gen_mode": "text_to_video",
                "resolution": "720p",
                "duration": 5,
                "aspect_ratio": "16:9",
            },
        }

    def _deps(self):
        return {
            "tg_send_message": AsyncMock(),
            "_main_menu_for": lambda _user: {},
            "_is_nav_or_menu_text": lambda _text: False,
            "_set_mode": lambda *_args: None,
            "_now": lambda: "now",
            "sb_clear_user_state": lambda *_args: None,
            "queue_name": "test",
        }

    async def test_charge_type_error_does_not_retry_without_original_reference(self):
        deps = self._deps()
        enqueue = AsyncMock()
        with (
            patch.object(handler, "calculate_kling3_turbo_price", return_value=5),
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", side_effect=TypeError("response parsing failed")) as charge,
            patch.object(handler, "enqueue_job", new=enqueue),
        ):
            result = await handler.handle_kling3_turbo_wait_prompt(
                chat_id=1, user_id=2, incoming_text="test prompt", st=self._state(), deps=deps,
            )

        self.assertTrue(result)
        charge.assert_called_once()
        self.assertTrue(charge.call_args.kwargs.get("ref_id"))
        enqueue.assert_not_awaited()
        self.assertIn("Не удалось подтвердить списание", deps["tg_send_message"].await_args.args[1])

    async def test_refund_failure_does_not_retry_with_new_reference_or_claim_success(self):
        deps = self._deps()
        with (
            patch.object(handler, "calculate_kling3_turbo_price", return_value=5),
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", side_effect=[None, TypeError("refund response lost")]) as billing,
            patch.object(handler, "enqueue_job", new=AsyncMock(side_effect=RuntimeError("queue unavailable"))),
        ):
            result = await handler.handle_kling3_turbo_wait_prompt(
                chat_id=1, user_id=2, incoming_text="test prompt", st=self._state(), deps=deps,
            )

        self.assertTrue(result)
        self.assertEqual(billing.call_count, 2)
        debit_ref = billing.call_args_list[0].kwargs["ref_id"]
        refund_ref = billing.call_args_list[1].kwargs["ref_id"]
        self.assertEqual(debit_ref, refund_ref)
        self.assertIn("не подтверждён", deps["tg_send_message"].await_args.args[1])

    async def test_successful_enqueue_failure_refund_uses_same_reference(self):
        deps = self._deps()
        with (
            patch.object(handler, "calculate_kling3_turbo_price", return_value=5),
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", return_value="ledger-id") as billing,
            patch.object(handler, "enqueue_job", new=AsyncMock(side_effect=RuntimeError("queue unavailable"))),
        ):
            result = await handler.handle_kling3_turbo_wait_prompt(
                chat_id=1, user_id=2, incoming_text="test prompt", st=self._state(), deps=deps,
            )

        self.assertTrue(result)
        self.assertEqual(billing.call_count, 2)
        self.assertEqual(billing.call_args_list[0].kwargs["ref_id"], billing.call_args_list[1].kwargs["ref_id"])
        self.assertIn("Токены возвращены", deps["tg_send_message"].await_args.args[1])


if __name__ == "__main__":
    unittest.main()