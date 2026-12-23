from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock, patch

import kling45_telegram_handler as handler


class Kling45TelegramHandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        context = patch.dict(os.environ, {"KLING45_PILOT_TELEGRAM_ID": "10"})
        context.start()
        self.addCleanup(context.stop)
        redis = patch.object(handler, "get_redis", new=AsyncMock())
        self.addCleanup(redis.stop)
        redis.start().return_value.set.return_value = True

    def _deps(self):
        return {
            "tg_send_message": AsyncMock(),
            "_main_menu_for": lambda _uid: {"keyboard": []},
            "_set_mode": lambda *_args: None,
            "_now": lambda: 123,
            "sb_clear_user_state": lambda _uid: None,
            "_is_nav_or_menu_text": lambda _text: False,
            "queue_name": "kling45-test",
        }

    def _state(self):
        return {"mode": "kling45_wait_prompt", "kling45_settings": {"duration": 5, "resolution": "480p"}}

    async def test_disabled_flag_never_charges_or_enqueues(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "0"}), \
             patch.object(handler, "charge_kling45_once") as charge, \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        charge.assert_not_called()
        enqueue.assert_not_awaited()

    async def test_other_account_cannot_reuse_pilot_prompt_state(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "charge_kling45_once") as charge, \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=11, user_id=11, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        charge.assert_not_called()
        enqueue.assert_not_awaited()
        self.assertIn("ограничен", deps["tg_send_message"].await_args.args[1])

    async def test_feature_flag_alone_never_charges_without_billing_readiness(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "0"}), \
             patch.object(handler, "charge_kling45_once") as charge, \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        charge.assert_not_called()
        enqueue.assert_not_awaited()
        sent = deps["tg_send_message"].await_args.args[1]
        self.assertIn("закрытую проверку", sent)

    async def test_invalid_prompt_is_rejected_before_charge_or_enqueue(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "normalize_kling45_prompt", side_effect=ValueError("prompt too long")), \
             patch.object(handler, "charge_kling45_once") as charge, \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="x" * 100, st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        charge.assert_not_called()
        enqueue.assert_not_awaited()
        sent = deps["tg_send_message"].await_args.args[1]
        self.assertIn("Проверь prompt Kling 4.5", sent)

    async def test_success_uses_atomic_charge_and_reliable_queue(self):
        deps = self._deps()
        job_capture = {}

        async def enqueue(job, *, queue_name, dedupe_ttl_sec):
            job_capture.update(job)
            self.assertEqual(queue_name, "kling45-test")
            self.assertEqual(dedupe_ttl_sec, 0)
            return job["job_id"]

        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "charge_kling45_once", return_value={"ok": True}) as charge, \
             patch.object(handler, "enqueue_reliable_job", new=enqueue), \
             patch.object(handler, "ensure_user_row") as ensure:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        ensure.assert_called_once_with(10)
        charge.assert_called_once()
        self.assertEqual(job_capture["kind"], "tg_kling45_video_run")
        self.assertEqual(job_capture["prompt"], "cinematic city")
        self.assertEqual(job_capture["charge_tokens"], 5)

    async def test_public_accepts_distinct_messages_but_deduplicates_redelivery(self):
        switches = {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1",
                    "KLING45_PUBLIC_ENABLED": "1", "KLING45_1080P_ENABLED": "1"}
        saved = set()

        async def reserve(key, _job_id, *, nx, ex):
            self.assertTrue(nx)
            self.assertGreater(ex, 0)
            if key in saved:
                return False
            saved.add(key)
            return True

        handler.get_redis.return_value.set.side_effect = reserve
        with patch.dict(os.environ, switches), patch("billing_db.get_balance", return_value=100), patch.object(
            handler, "charge_kling45_once", return_value={"ok": True}
        ) as charge, patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue, patch.object(
            handler, "ensure_user_row"
        ):
            for message_id, resolution in [(81, "480p"), (82, "1080p"), (82, "1080p"), (83, "480p")]:
                state = self._state()
                state["kling45_settings"]["resolution"] = resolution
                self.assertTrue(await handler.handle_kling45_wait_prompt(
                    chat_id=10, user_id=10, message_id=message_id, incoming_text="synthetic video",
                    st=state, deps=self._deps(),
                ))
        self.assertEqual([call.args for call in charge.call_args_list], [(10, 5), (10, 20), (10, 5)])
        self.assertEqual(
            [(call.args[0]["resolution"], call.args[0]["duration"], call.args[0]["charge_tokens"])
             for call in enqueue.await_args_list],
            [("480p", 5, 5), ("1080p", 5, 20), ("480p", 5, 5)],
        )
        self.assertEqual(len(saved), 3)

    async def test_uncertain_enqueue_keeps_charge_and_warns_do_not_retry(self):
        deps = self._deps()
        state = self._state()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "ensure_user_row") as ensure, \
             patch.object(handler, "charge_kling45_once", return_value={"ok": True}), \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("redis timeout"))), \
             patch.object(handler, "reliable_job_was_enqueued", new=AsyncMock(return_value=None)), \
             patch.object(handler, "refund_kling45_once") as refund:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=state, deps=deps
            )
        self.assertTrue(handled)
        refund.assert_not_called()
        sent = deps["tg_send_message"].await_args.args[1]
        self.assertIn("повторно запускать", sent)

    async def test_proven_enqueue_failure_refunds_once(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "ensure_user_row") as ensure, \
             patch.object(handler, "charge_kling45_once", return_value={"ok": True}), \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock(side_effect=RuntimeError("redis down"))), \
             patch.object(handler, "reliable_job_was_enqueued", new=AsyncMock(return_value=False)), \
             patch.object(handler, "refund_kling45_once", return_value=True) as refund:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        refund.assert_called_once()

    async def test_charge_outcome_unknown_does_not_enqueue_or_suggest_retry(self):
        deps = self._deps()
        with patch.dict(os.environ, {"KLING45_TG_ENABLED": "1", "KLING45_TG_BILLING_READY": "1"}), \
             patch.object(handler, "ensure_user_row") as ensure, \
             patch.object(handler, "charge_kling45_once", side_effect=RuntimeError("debit outcome is unconfirmed")), \
             patch.object(handler, "enqueue_reliable_job", new=AsyncMock()) as enqueue:
            handled = await handler.handle_kling45_wait_prompt(
                chat_id=10, user_id=10, incoming_text="cinematic city", st=self._state(), deps=deps
            )
        self.assertTrue(handled)
        enqueue.assert_not_awaited()
        sent = deps["tg_send_message"].await_args.args[1]
        self.assertIn("Не повторяй запуск", sent)


if __name__ == "__main__":
    unittest.main()
