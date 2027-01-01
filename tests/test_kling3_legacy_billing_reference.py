import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import kling3_flow as flow
import kling3_runner as runner
import kling3_telegram_handler as handler


class Kling3LegacyBillingReferenceTests(unittest.IsolatedAsyncioTestCase):
    def _state(self):
        return {"mode": "kling3_wait_prompt", "kling3_settings": {"resolution": "720", "duration": 5}}

    def _deps(self, state):
        def set_mode(_chat_id, _user_id, mode):
            state["mode"] = mode
        return {
            "tg_send_message": AsyncMock(), "_main_menu_for": lambda _uid: {},
            "_set_mode": Mock(side_effect=set_mode), "_now": lambda: "now",
            "sb_clear_user_state": Mock(),
        }

    async def _run(self, state, deps):
        return await handler.handle_kling3_wait_prompt(
            chat_id=1, user_id=2, incoming_text="mock prompt", st=state, deps=deps,
        )

    def _assert_finished(self, state, deps):
        self.assertNotIn("kling3_settings", state)
        self.assertEqual(state["mode"], "chat")
        deps["sb_clear_user_state"].assert_called_once_with(2)

    def test_reference_is_canonical_uuid(self):
        ref = handler._new_kling3_billing_ref()
        self.assertEqual(str(UUID(ref)), ref)

    async def test_lost_debit_response_does_not_retry_or_start_provider(self):
        state = self._state()
        deps = self._deps(state)
        with (
            patch.object(handler, "ensure_user_row"),
            patch.object(handler, "get_balance", return_value=100),
            patch.object(handler, "add_tokens", side_effect=TimeoutError("private")) as billing,
            patch.object(handler, "run_kling3_task_and_wait", new=AsyncMock()) as generate,
            patch("builtins.print"),
        ):
            self.assertTrue(await self._run(state, deps))
        billing.assert_called_once()
        generate.assert_not_awaited()
        self._assert_finished(state, deps)
        self.assertIn("Списание не подтверждено", deps["tg_send_message"].await_args.args[1])

    async def test_progress_and_result_delivery_failures_do_not_refund_or_recreate(self):
        state = self._state()
        deps = self._deps(state)
        deps["tg_send_message"].side_effect = RuntimeError("private Telegram error")
        with (
            patch.object(handler, "ensure_user_row"),
            patch.object(handler, "get_balance", return_value=100),
            patch.object(handler, "add_tokens", return_value="ledger") as billing,
            patch.object(handler, "run_kling3_task_and_wait", new=AsyncMock(return_value=("task-1", {}, "https://example.invalid/video"))) as generate,
            patch("builtins.print") as log,
        ):
            self.assertTrue(await self._run(state, deps))
            self.assertFalse(await self._run(state, deps))
        billing.assert_called_once()
        generate.assert_awaited_once()
        self._assert_finished(state, deps)
        self.assertIn("result notification failed", str(log.call_args))
        self.assertNotIn("private Telegram error", str(log.call_args))

    async def test_ambiguous_provider_failure_does_not_refund(self):
        state = self._state()
        deps = self._deps(state)
        with (
            patch.object(handler, "ensure_user_row"),
            patch.object(handler, "get_balance", return_value=100),
            patch.object(handler, "add_tokens", return_value="ledger") as billing,
            patch.object(handler, "run_kling3_task_and_wait", new=AsyncMock(side_effect=runner.Kling3RunnerError("private timeout", task_id="task-1"))),
            patch("builtins.print") as log,
        ):
            self.assertTrue(await self._run(state, deps))
        billing.assert_called_once()
        self._assert_finished(state, deps)
        msg = deps["tg_send_message"].await_args.args[1]
        self.assertIn("не подтверждён", msg)
        self.assertNotIn("Токены возвращены", msg)
        self.assertNotIn("private timeout", msg + str(log.call_args))
        self.assertIn("task-1", str(log.call_args))

    async def test_confirmed_failures_refund_exact_same_reference(self):
        for stage in ("pre_submit", "terminal_failure"):
            with self.subTest(stage=stage):
                state = self._state()
                deps = self._deps(state)
                with (
                    patch.object(handler, "ensure_user_row"),
                    patch.object(handler, "get_balance", return_value=100),
                    patch.object(handler, "add_tokens", return_value="ledger") as billing,
                    patch.object(handler, "run_kling3_task_and_wait", new=AsyncMock(side_effect=runner.Kling3RefundableError("failed", stage=stage))),
                ):
                    self.assertTrue(await self._run(state, deps))
                self.assertEqual(billing.call_count, 2)
                debit, refund = billing.call_args_list
                ref = debit.kwargs["ref_id"]
                self.assertEqual(str(UUID(ref)), ref)
                self.assertEqual(refund.kwargs["ref_id"], ref)
                self.assertEqual(refund.args[1], -debit.args[1])
                self.assertEqual(refund.kwargs["meta"]["stage"], stage)
                self.assertIn("Токены возвращены", deps["tg_send_message"].await_args.args[1])

    async def test_refund_response_lost_is_not_retried_or_claimed(self):
        state = self._state()
        deps = self._deps(state)
        with (
            patch.object(handler, "ensure_user_row"),
            patch.object(handler, "get_balance", return_value=100),
            patch.object(handler, "add_tokens", side_effect=["ledger", TimeoutError("private")]) as billing,
            patch.object(handler, "run_kling3_task_and_wait", new=AsyncMock(side_effect=runner.Kling3RefundableError("failed", stage="terminal_failure"))),
            patch("builtins.print"),
        ):
            self.assertTrue(await self._run(state, deps))
        self.assertEqual(billing.call_count, 2)
        self.assertIn("возврат токенов не подтверждён", deps["tg_send_message"].await_args.args[1])


class Kling3RunnerOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_pre_submit_missing_key_is_refundable_without_http(self):
        with (
            patch.object(flow, "PIAPI_KEY", None),
            patch.object(flow.httpx, "AsyncClient") as client,
        ):
            with self.assertRaises(runner.Kling3RefundableError) as caught:
                await runner.run_kling3_task_and_wait(resolution="720", enable_audio=False)
        self.assertEqual(caught.exception.stage, "pre_submit")
        client.assert_not_called()

    async def test_create_transport_failure_is_not_refundable(self):
        with patch.object(runner, "create_kling3_task", new=AsyncMock(side_effect=flow.Kling3Error("lost response"))):
            with self.assertRaises(runner.Kling3RunnerError) as caught:
                await runner.run_kling3_task_and_wait(resolution="720", enable_audio=False)
        self.assertNotIsInstance(caught.exception, runner.Kling3RefundableError)

    async def test_poll_failure_retains_task_id_without_refund(self):
        with (
            patch.object(runner, "create_kling3_task", new=AsyncMock(return_value={"data": {"task_id": "task-1"}})),
            patch.object(runner, "get_kling3_task", new=AsyncMock(side_effect=flow.Kling3Error("lost status"))),
        ):
            with self.assertRaises(runner.Kling3RunnerError) as caught:
                await runner.run_kling3_task_and_wait(resolution="720", enable_audio=False)
        self.assertNotIsInstance(caught.exception, runner.Kling3RefundableError)
        self.assertEqual(caught.exception.task_id, "task-1")

    async def test_observed_terminal_failure_is_refundable(self):
        with (
            patch.object(runner, "create_kling3_task", new=AsyncMock(return_value={"data": {"task_id": "task-1"}})),
            patch.object(runner, "get_kling3_task", new=AsyncMock(return_value={"data": {"status": "failed"}})),
        ):
            with self.assertRaises(runner.Kling3RefundableError) as caught:
                await runner.run_kling3_task_and_wait(resolution="720", enable_audio=False)
        self.assertEqual(caught.exception.stage, "terminal_failure")
        self.assertEqual(caught.exception.task_id, "task-1")


if __name__ == "__main__":
    unittest.main()
