from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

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

    def _deps(self, state):
        def set_mode(_chat_id, _user_id, mode):
            state["mode"] = mode

        return {
            "tg_send_message": AsyncMock(),
            "_main_menu_for": lambda _user: {},
            "_is_nav_or_menu_text": lambda _text: False,
            "_set_mode": Mock(side_effect=set_mode),
            "_now": lambda: "now",
            "sb_clear_user_state": Mock(),
            "queue_name": "test",
        }

    async def _run(self, state, deps):
        return await handler.handle_kling3_turbo_wait_prompt(
            chat_id=1, user_id=2, incoming_text="test prompt", st=state, deps=deps,
        )

    def _assert_finished(self, state, deps):
        self.assertEqual(state["mode"], "chat")
        self.assertNotIn("kling3_turbo_settings", state)
        deps["sb_clear_user_state"].assert_called_once_with(2)

    async def test_ambiguous_charge_never_retries_or_enqueues(self):
        state = self._state()
        deps = self._deps(state)
        enqueue = AsyncMock()
        with (
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", side_effect=TypeError("private response")) as charge,
            patch.object(handler, "enqueue_job", new=enqueue),
            patch("builtins.print") as log,
        ):
            self.assertTrue(await self._run(state, deps))

        charge.assert_called_once()
        ref = charge.call_args.kwargs["ref_id"]
        self.assertEqual(str(UUID(ref)), ref)
        enqueue.assert_not_awaited()
        self._assert_finished(state, deps)
        message = deps["tg_send_message"].await_args.args[1]
        self.assertIn("Не удалось подтвердить списание", message)
        self.assertIn(ref, message)
        self.assertNotIn("private response", message + str(log.call_args))

    async def test_lost_queue_response_does_not_refund_committed_job(self):
        state = self._state()
        deps = self._deps(state)
        committed = []

        async def push_then_lose_response(job, *, queue_name):
            committed.append((dict(job), queue_name))
            raise TimeoutError("private connection details")

        with (
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", return_value="ledger-id") as billing,
            patch.object(handler, "enqueue_job", new=AsyncMock(side_effect=push_then_lose_response)) as enqueue,
            patch("builtins.print") as log,
        ):
            self.assertTrue(await self._run(state, deps))
            self.assertFalse(await self._run(state, deps))

        billing.assert_called_once()
        enqueue.assert_awaited_once()
        self.assertEqual(len(committed), 1)
        job, queue = committed[0]
        self.assertEqual(queue, "test")
        ref = billing.call_args.kwargs["ref_id"]
        self.assertEqual(str(UUID(ref)), ref)
        self.assertEqual(job["charge_ref_id"], ref)
        self.assertEqual(job["refund_reason"], "kling3_turbo_refund")
        self.assertEqual(job["charge_tokens"], -billing.call_args.args[1])
        self._assert_finished(state, deps)
        message = deps["tg_send_message"].await_args.args[1]
        self.assertIn("не подтверждён", message)
        self.assertIn(ref, message)
        self.assertNotIn("Токены возвращены", message)
        self.assertNotIn("private connection details", message + str(log.call_args))
        self.assertIn(job["job_id"], str(log.call_args))

    async def test_queue_error_before_push_also_requires_reconciliation(self):
        state = self._state()
        deps = self._deps(state)
        with (
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", return_value="ledger-id") as billing,
            patch.object(handler, "enqueue_job", new=AsyncMock(side_effect=RuntimeError("queue unavailable"))),
            patch("builtins.print"),
        ):
            self.assertTrue(await self._run(state, deps))

        billing.assert_called_once()
        self._assert_finished(state, deps)
        self.assertIn("для сверки", deps["tg_send_message"].await_args.args[1])

    async def test_success_propagates_canonical_reference_to_existing_queue(self):
        state = self._state()
        deps = self._deps(state)
        enqueue = AsyncMock(return_value="job-id")
        with (
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", return_value="ledger-id") as billing,
            patch.object(handler, "enqueue_job", new=enqueue),
        ):
            self.assertTrue(await self._run(state, deps))

        billing.assert_called_once()
        enqueue.assert_awaited_once()
        job = enqueue.await_args.args[0]
        ref = billing.call_args.kwargs["ref_id"]
        self.assertEqual(str(UUID(ref)), ref)
        self.assertEqual(job["charge_ref_id"], ref)
        self.assertEqual(job["kind"], "tg_kling3_turbo_video_run")
        self.assertEqual(enqueue.await_args.kwargs["queue_name"], "test")
        self.assertEqual(billing.call_args.args[1], -6)
        self._assert_finished(state, deps)
        self.assertIn("поставлен в очередь", deps["tg_send_message"].await_args.args[1])

    async def test_insufficient_balance_does_not_charge_or_enqueue(self):
        state = self._state()
        deps = self._deps(state)
        enqueue = AsyncMock()
        with (
            patch.object(handler, "get_balance", return_value=0),
            patch.object(handler, "add_tokens") as billing,
            patch.object(handler, "enqueue_job", new=enqueue),
        ):
            self.assertTrue(await self._run(state, deps))

        billing.assert_not_called()
        enqueue.assert_not_awaited()
        self.assertIn("Недостаточно токенов", deps["tg_send_message"].await_args.args[1])
        self.assertEqual(state["mode"], "kling3_turbo_wait_prompt")

    async def test_notification_failure_after_success_does_not_refund(self):
        state = self._state()
        deps = self._deps(state)
        deps["tg_send_message"].side_effect = RuntimeError("telegram response lost")
        enqueue = AsyncMock(return_value="job-id")
        with (
            patch.object(handler, "get_balance", return_value=20),
            patch.object(handler, "add_tokens", return_value="ledger-id") as billing,
            patch.object(handler, "enqueue_job", new=enqueue),
        ):
            with self.assertRaisesRegex(RuntimeError, "telegram response lost"):
                await self._run(state, deps)

        billing.assert_called_once()
        enqueue.assert_awaited_once()
        self._assert_finished(state, deps)


if __name__ == "__main__":
    unittest.main()
