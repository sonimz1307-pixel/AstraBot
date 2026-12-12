import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

import main as bot
from app.routers import web_workspace_api as site


class MusicTariffParityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {
            "WORKSPACE_MUSIC_COST_TOKENS": "7",
            "WORKSPACE_UDIO_COST_TOKENS": "0",
        }))
        self.enterContext(patch.object(bot, "STATE", {}))
        self.enterContext(patch.object(bot, "PROCESSED_MESSAGES", {}))
        self.enterContext(patch.object(bot, "WEBHOOK_SECRET", "fixture"))
        for name in (
            "_schedule_track_user_activity", "sb_clear_user_state", "sb_set_user_state", "ensure_user_row",
        ):
            self.enterContext(patch.object(bot, name))
        self.enterContext(patch.object(bot, "sb_get_user_state", return_value=(None, None)))
        self.enterContext(patch.object(bot, "_seedance25_update_needs_shared_lookup", return_value=False))
        self.bot_balance = self.enterContext(patch.object(bot, "get_balance", return_value=25))
        self.telegram_message = self.enterContext(patch.object(bot, "tg_send_message", new_callable=AsyncMock))
        self.bot_charge = self.enterContext(patch.object(bot, "add_tokens"))
        self.bot_ledger = self.enterContext(patch.object(bot, "ledger_ref_exists", return_value=False))
        self.bot_queue = self.enterContext(patch.object(bot, "enqueue_job", new_callable=AsyncMock))
        self.enterContext(patch.object(site, "ensure_user_row"))
        self.enterContext(patch.object(site, "get_balance", return_value=25))
        self.site_insert = self.enterContext(patch.object(
            site, "_insert_workspace_music_generation", side_effect=lambda row: row["id"],
        ))
        self.site_update = self.enterContext(patch.object(site, "_update_workspace_music_generation"))
        self.site_charge = self.enterContext(patch.object(site, "add_tokens"))
        self.site_queue = self.enterContext(patch.object(site, "enqueue_reliable_job", new_callable=AsyncMock))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bot.app), base_url="http://test",
        ))

    async def send(self, message_id, **message):
        response = await self.client.post("/webhook/fixture", json={"message": {
            "message_id": message_id,
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            **message,
        }})
        self.assertEqual(response.status_code, 200, response.text)

    async def open_music(self, ai, idea, **settings):
        await self.send(1, web_app_data={"data": json.dumps({
            "type": "music_settings", "ai": ai, "mode": "idea",
            "provider": "sunoapi" if ai == "suno" else "piapi",
            "gpt_description_prompt": idea,
            **settings,
        })})

    async def test_configured_suno_price_reaches_both_interfaces_and_both_charges(self):
        bootstrap = await site.workspace_bootstrap(user=None)
        self.assertEqual(bootstrap["music_tariffs"], {"suno": 7, "udio": 0})
        miniapp = await self.client.get("/webapp/music")
        self.assertIn("Suno • 7 ток.", miniapp.text)
        self.assertIn('data-expected-tokens="7"', miniapp.text)

        website_result = await site.workspace_music_run(
            site.MusicGenerateIn(ai="suno", idea_text="Fixture", expected_tokens=7),
            user={"telegram_user_id": 123},
        )
        await self.open_music("suno", "Fixture", expected_tokens=7)

        self.assertEqual(website_result["cost_tokens"], 7)
        self.assertEqual(self.site_insert.call_args.args[0]["charge_tokens"], 0)
        self.site_update.assert_called_once_with(website_result["generation_id"], {"charge_tokens": 7})
        self.assertEqual(self.site_queue.await_args.args[0]["charge_tokens"], 7)
        self.assertEqual(self.site_charge.call_args.args, (123, -7))
        self.assertEqual(self.bot_queue.await_args.args[0]["charge_tokens"], 7)
        self.assertEqual(self.bot_charge.call_args.kwargs["ref_id"], self.bot_queue.await_args.args[0]["job_id"])
        self.assertEqual(self.bot_charge.call_args.args, (123, -7))
        self.assertEqual(self.bot_charge.call_args.kwargs["reason"], "suno_music")

    async def test_default_udio_stays_free_when_idea_arrives_in_a_second_message(self):
        await self.open_music("udio", "")
        self.bot_queue.assert_not_awaited()
        await self.send(2, text="A fixture idea")
        self.bot_queue.assert_awaited_once()
        self.assertNotIn("charge_tokens", self.bot_queue.await_args.args[0])
        self.bot_charge.assert_not_called()

    async def test_configured_udio_price_is_applied_with_udio_refund_reason(self):
        with patch.dict(os.environ, {"WORKSPACE_UDIO_COST_TOKENS": "3"}):
            website_result = await site.workspace_music_run(
                site.MusicGenerateIn(ai="udio", idea_text="Fixture"),
                user={"telegram_user_id": 123},
            )
            await self.open_music("udio", "Fixture")
        self.assertEqual(website_result["cost_tokens"], 3)
        self.assertEqual(self.bot_charge.call_args.args, (123, -3))
        self.assertEqual(self.bot_charge.call_args.kwargs["reason"], "udio_music")
        job = self.bot_queue.await_args.args[0]
        self.assertEqual(job["charge_tokens"], 3)
        self.assertEqual(job["refund_reason"], "udio_music_refund")

    async def test_refund_uses_the_same_configured_price_when_queue_fails(self):
        self.bot_queue.side_effect = RuntimeError("Fixture queue error")
        await self.open_music("suno", "Fixture")
        self.assertEqual(
            [(call.args, call.kwargs["reason"]) for call in self.bot_charge.call_args_list],
            [((123, -7), "suno_music"), ((123, 7), "suno_music_refund")],
        )
        self.assertEqual(
            self.bot_charge.call_args_list[0].kwargs["ref_id"],
            self.bot_charge.call_args_list[1].kwargs["ref_id"],
        )

    async def test_unconfirmed_enqueue_keeps_the_debit_and_gives_a_reference(self):
        async def unconfirmed(job, **kwargs):
            raise bot.QueueEnqueueUnconfirmed(job["job_id"])

        self.bot_queue.side_effect = unconfirmed
        await self.open_music("suno", "Fixture")
        job_id = self.bot_queue.await_args.args[0]["job_id"]
        self.bot_charge.assert_called_once()
        self.assertEqual(self.bot_charge.call_args.kwargs["ref_id"], job_id)
        self.assertIn(job_id, self.telegram_message.await_args.args[1])
        self.assertIn("Не отправляй этот запрос повторно", self.telegram_message.await_args.args[1])
        self.assertNotEqual(bot._ensure_state(123, 123).get("mode"), "suno_music")

    async def test_bot_uses_stable_request_id_and_does_not_double_charge_on_same_update_retry(self):
        settings = {
            "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
            "gpt_description_prompt": "Fixture",
        }
        self.bot_ledger.side_effect = [False, False, False, True]
        self.bot_balance.side_effect = [25]

        first = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings=settings, message_id=77,
        )
        first_job = self.bot_queue.await_args_list[0].args[0]
        second = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings=settings, message_id=77,
        )
        second_job = self.bot_queue.await_args_list[1].args[0]

        self.assertTrue(first)
        self.assertTrue(second)
        self.assertEqual(first_job["job_id"], second_job["job_id"])
        self.bot_charge.assert_called_once()
        self.bot_balance.assert_called_once()
        self.assertEqual(self.bot_queue.await_count, 2)

    async def test_bot_does_not_requeue_a_request_that_was_already_refunded(self):
        self.bot_ledger.side_effect = [True]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=83,
        )
        self.assertFalse(result)
        self.bot_charge.assert_not_called()
        self.bot_balance.assert_not_called()
        self.bot_queue.assert_not_awaited()
        self.assertIn("уже был возвращён", self.telegram_message.await_args.args[1])

    async def test_bot_reconciles_lost_charge_response_by_stable_ledger_ref(self):
        self.bot_charge.side_effect = TimeoutError("fixture lost debit response")
        self.bot_ledger.side_effect = [False, False, True]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=78,
        )
        self.assertTrue(result)
        self.bot_charge.assert_called_once()
        self.bot_queue.assert_awaited_once()
        self.assertEqual(
            self.bot_queue.await_args.args[0]["job_id"],
            self.bot_charge.call_args.kwargs["ref_id"],
        )

    async def test_bot_does_not_enqueue_when_charge_is_confirmed_absent(self):
        self.bot_charge.side_effect = TimeoutError("fixture debit failed")
        self.bot_ledger.side_effect = [False, False, False]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=79,
        )
        self.assertFalse(result)
        self.bot_charge.assert_called_once()
        self.bot_queue.assert_not_awaited()
        self.assertIn("Токены не списаны", self.telegram_message.await_args.args[1])

    async def test_bot_does_not_enqueue_when_charge_status_is_unknown(self):
        self.bot_charge.side_effect = TimeoutError("fixture debit outcome unknown")
        self.bot_ledger.side_effect = [False, False, TimeoutError("fixture ledger lookup failed")]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=80,
        )
        self.assertFalse(result)
        self.bot_queue.assert_not_awaited()
        self.assertIn("Не отправляй запрос повторно", self.telegram_message.await_args.args[1])
        self.assertIn(self.bot_charge.call_args.kwargs["ref_id"], self.telegram_message.await_args.args[1])

    async def test_bot_confirms_refund_after_lost_refund_response(self):
        self.bot_charge.side_effect = [None, TimeoutError("fixture lost refund response")]
        self.bot_queue.side_effect = RuntimeError("fixture queue rejection")
        self.bot_ledger.side_effect = [False, False, False, True]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=81,
        )
        self.assertFalse(result)
        self.assertEqual(self.bot_charge.call_count, 2)
        self.assertEqual(self.bot_charge.call_args_list[1].kwargs["reason"], "suno_music_refund")
        self.assertIn("Токены возвращены", self.telegram_message.await_args.args[1])

    async def test_bot_does_not_restore_music_context_when_refund_is_unconfirmed(self):
        self.bot_charge.side_effect = [None, TimeoutError("fixture refund response lost")]
        self.bot_queue.side_effect = RuntimeError("fixture queue rejection")
        self.bot_ledger.side_effect = [False, False, False, TimeoutError("fixture refund lookup failed")]
        result = await bot._submit_telegram_music(
            chat_id=123, user_id=123, state={}, settings={
                "ai": "suno", "provider": "sunoapi", "music_mode": "prompt",
                "gpt_description_prompt": "Fixture",
            }, message_id=82,
        )
        self.assertFalse(result)
        self.assertNotEqual(bot._ensure_state(123, 123).get("mode"), "music_wait_text")
        self.assertIn("Статус возврата не подтверждён", self.telegram_message.await_args.args[1])
        self.assertIn("Не отправляй запрос повторно", self.telegram_message.await_args.args[1])

    async def test_zero_suno_price_never_calls_token_ledger(self):
        with patch.dict(os.environ, {"WORKSPACE_MUSIC_COST_TOKENS": "0"}):
            await self.open_music("suno", "Fixture")
        self.bot_queue.assert_awaited_once()
        self.bot_charge.assert_not_called()

    async def test_site_rejects_stale_tariff_before_billing_or_queue(self):
        with patch.object(site, "ensure_user_row") as ensure:
            with self.assertRaises(HTTPException) as changed:
                await site.workspace_music_run(
                    site.MusicGenerateIn(ai="suno", idea_text="Fixture", expected_tokens=2),
                    user={"telegram_user_id": 123},
                )
        self.assertEqual(changed.exception.status_code, 409)
        ensure.assert_not_called()
        self.site_charge.assert_not_called()
        self.site_queue.assert_not_awaited()

    async def test_bot_rejects_stale_tariff_with_embedded_prompt(self):
        await self.open_music("suno", "Fixture", expected_tokens=2)
        self.assertIn("Тариф изменился", self.telegram_message.await_args.args[1])
        self.assertIn("7 ток.", self.telegram_message.await_args.args[1])
        self.bot_charge.assert_not_called()
        self.bot_queue.assert_not_awaited()

    async def test_bot_checks_zero_quote_when_the_prompt_arrives_later(self):
        await self.open_music("udio", "", expected_tokens=0)
        with patch.dict(os.environ, {"WORKSPACE_UDIO_COST_TOKENS": "3"}):
            await self.send(2, text="A fixture idea")
        self.assertIn("Тариф изменился", self.telegram_message.await_args.args[1])
        self.bot_charge.assert_not_called()
        self.bot_queue.assert_not_awaited()

    async def test_site_storage_failure_stops_before_charging(self):
        self.site_insert.side_effect = TimeoutError("fixture storage timeout")
        with patch.object(site, "_mark_workspace_music_failed") as mark:
            with self.assertRaises(HTTPException) as unavailable:
                await site.workspace_music_run(
                    site.MusicGenerateIn(ai="suno", idea_text="Fixture"),
                    user={"telegram_user_id": 123},
                )
        self.assertEqual(unavailable.exception.status_code, 503)
        self.assertIn("Токены не списаны", unavailable.exception.detail)
        self.site_charge.assert_not_called()
        self.site_queue.assert_not_awaited()
        self.assertEqual(mark.call_args.args[0], self.site_insert.call_args.args[0]["id"])
        self.assertEqual(mark.call_args.kwargs["error_code"], "storage_error")

    async def test_site_checks_saved_debit_after_losing_billing_response(self):
        self.site_charge.side_effect = TimeoutError("fixture lost debit response")
        with patch.object(site, "ledger_ref_exists", return_value=True) as ledger:
            result = await site.workspace_music_run(
                site.MusicGenerateIn(ai="suno", idea_text="Fixture"),
                user={"telegram_user_id": 123},
            )
        self.site_charge.assert_called_once()
        ref_id = self.site_charge.call_args.kwargs["ref_id"]
        ledger.assert_called_once_with(reason="workspace_music", ref_id=ref_id)
        self.site_update.assert_called_once_with(result["generation_id"], {"charge_tokens": 7})
        self.site_queue.assert_awaited_once()
        self.assertEqual(self.site_queue.await_args.args[0]["charge_ref_id"], ref_id)
        self.assertEqual(result["generation_id"], self.site_insert.call_args.args[0]["id"])


    async def test_site_continues_when_charge_evidence_update_fails_but_debit_succeeded(self):
        self.site_update.side_effect = TimeoutError("fixture history update timeout")
        result = await site.workspace_music_run(
            site.MusicGenerateIn(ai="suno", idea_text="Fixture"),
            user={"telegram_user_id": 123},
        )
        self.site_charge.assert_called_once()
        self.site_update.assert_called_once_with(result["generation_id"], {"charge_tokens": 7})
        self.site_queue.assert_awaited_once()
        self.assertEqual(result["cost_tokens"], 7)

    async def test_site_does_not_enqueue_when_billing_cannot_be_confirmed(self):
        self.site_charge.side_effect = TimeoutError("fixture debit timeout")
        with (
            patch.object(site, "ledger_ref_exists", side_effect=TimeoutError("fixture ledger outage")),
            patch.object(site, "_mark_workspace_music_failed") as mark,
        ):
            with self.assertRaises(HTTPException) as unavailable:
                await site.workspace_music_run(
                    site.MusicGenerateIn(ai="suno", idea_text="Fixture"),
                    user={"telegram_user_id": 123},
                )
        self.assertEqual(unavailable.exception.status_code, 503)
        self.site_charge.assert_called_once()
        self.assertEqual(self.site_insert.call_args.args[0]["charge_tokens"], 0)
        self.site_update.assert_not_called()
        self.assertIn(self.site_charge.call_args.kwargs["ref_id"], unavailable.exception.detail)
        self.site_queue.assert_not_awaited()
        self.assertEqual(mark.call_args.kwargs["error_code"], "billing_unconfirmed")
