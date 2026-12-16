"""Regression: reply-keyboard -> inline launch -> signed T-Bank checkout.

All Telegram, database and payment calls are local stubs. No money is charged.
"""
import ast
import asyncio
import logging
import hashlib
import hmac
import json
import os
import re
import time
import types
import unittest
import urllib.parse
from uuid import uuid4
from typing import Any, Dict, Optional, Tuple

import tg_update_queue
from unittest.mock import AsyncMock, Mock, call, patch

from test_yookassa_dual_shop import ROOT, ENV, accounts, extract_functions, with_tg_payments


TOKEN = 'offline-cabinet-bot-token'


def signed_data(uid=42, *, age=0, token=TOKEN):
    data = {'auth_date': str(int(time.time()) - age), 'user': json.dumps({'id': uid}),
            'query_id': 'offline-session', 'signature': 'offline-telegram-signature'}
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    data['hash'] = hmac.new(secret, '\n'.join(f'{k}={v}' for k, v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(data)


class CabinetAuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, dict(ENV, YOOKASSA_NEW_MODE='all',
            YOOKASSA_DEFAULT_ACCOUNT='new', YOOKASSA_LEGACY_CHECKOUT_ENABLED='false'), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.send = AsyncMock()
        self.save_email = Mock()
        self.create = AsyncMock(return_value=('offline-payment', 'https://checkout.example.invalid/paid'))
        self.scope = extract_functions({
            '_verify_telegram_webapp_init_data', '_tg_payment_authenticated', '_tg_user_id_from_request',
            'tg_topup_create', 'tg_subscription_create', 'tg_account_info', 'tg_balance_history',
            '_handle_account_entry_message', '_handle_partner_referral_message', '_main_menu_keyboard',
        }, dict(
            Any=Any, Dict=Dict, Optional=Optional, Tuple=Tuple, Request=object, asyncio=asyncio, logging=logging,
            urllib=urllib, json=json, time=time, hmac=hmac, hashlib=hashlib,
            TELEGRAM_BOT_TOKEN=TOKEN, WEBAPP_ACCOUNT_URL='https://app.example.invalid/webapp/account',
            WEBAPP_KLING_URL='https://app.example.invalid/webapp/kling',
            WEBAPP_MUSIC_URL='https://app.example.invalid/webapp/music',
            WEBAPP_PROMPTS_URL='https://app.example.invalid/webapp/prompts',
            WEBAPP_TOPUP_URL='https://app.example.invalid/webapp/topup',
            NABEX_PUBLIC_SITE_URL='https://nabex.ru',
            NABEX_SUPPORT_URL='https://t.me/HelpNeiroAstra',
            _with_uid=lambda url, uid: url + '?' + urllib.parse.urlencode({'uid': uid}),
            _telegram_message_text=lambda message: message.get('text', ''),
            _tg_account_ref_links_for=Mock(return_value=(
                'NABABC123', 'https://nabex.ru/?ref=NABABC123',
                'https://t.me/NeiroAstraBot?start=ref_NABABC123',
            )),
            _tg_partner_balance_for=Mock(return_value={'available_balance_rub': 0}),
            _partner_payout_bot_url=lambda: '',
            ensure_user_row=Mock(), get_balance=Mock(return_value=15),
            get_balance_history=Mock(return_value=[{'delta': 5}]),
            tg_send_message=self.send, _yookassa_enabled=lambda: True,
            _find_pack_by_tokens=lambda tokens: {'tokens': 5, 'rub': 65, 'stars': 33} if tokens == 5 else None,
            checkout_shop=accounts.checkout_shop, create_yookassa_payment=self.create,
            sb_get_user_email=Mock(return_value='buyer@example.invalid'), sb_set_user_email=self.save_email,
            _EMAIL_RE=re.compile(r'.+@.+\..+'),
            _public_subscription_plan_for_tg=lambda code: {'name': 'Pulse', 'price_rub': 210, 'tokens': 20, 'duration_days': 30},
            get_current_subscription=lambda uid: {'is_active': False},
            _subscription_public_payload_for_tg=lambda uid: {},
        ))
        with_tg_payments(self.scope)

    @staticmethod
    def message(text='', data=None, *, private=True):
        msg = {'text': text, 'from': {'id': 42}, 'chat': {'id': 42 if private else -100,
                'type': 'private' if private else 'group'}}
        if data is not None:
            msg['web_app_data'] = {'data': json.dumps(data)}
        return msg

    def request(self, raw, *, selected=None):
        return types.SimpleNamespace(headers={'X-Telegram-Init-Data': raw}, query_params={'uid': '777'},
            json=AsyncMock(return_value={'uid': 777, 'tokens': 5, 'plan_code': 'pulse',
                'payment_account': selected, 'email': 'buyer@example.invalid'}))

    async def test_keyboard_then_inline_launch_uses_trusted_sender(self):
        keyboard = self.scope['_main_menu_keyboard'](user_id=42)
        button = next(b for row in keyboard['keyboard'] for b in row if b['text'] == '👤 Кабинет')
        self.assertNotIn('web_app', button)
        self.assertTrue(await self.scope['_handle_account_entry_message'](self.message(button['text'])))
        markup = self.send.call_args.kwargs['reply_markup']
        self.assertEqual(markup['inline_keyboard'][0][0]['web_app']['url'],
                         'https://app.example.invalid/webapp/account?uid=42')

    async def test_old_keyboard_bridge_ignores_client_user_id(self):
        self.assertTrue(await self.scope['_handle_account_entry_message'](
            self.message(data={'action': 'open_account', 'uid': 999, 'url': 'https://evil.example.invalid'})))
        self.assertEqual(self.send.call_args.args[0], 42)
        url = self.send.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['web_app']['url']
        self.assertEqual(url, 'https://app.example.invalid/webapp/account?uid=42')

    async def test_cabinet_commands_and_deep_link(self):
        for text in ['/cabinet', '/account', '/start cabinet', '/cabinet@ExampleBot']:
            with self.subTest(text=text):
                self.assertTrue(await self.scope['_handle_account_entry_message'](self.message(text)))

    async def test_other_messages_and_payout_still_reach_existing_handlers(self):
        for msg in [self.message('/start referral_code'), self.message('generation prompt'),
                    self.message(data={'action': 'partner_payout'})]:
            self.assertFalse(await self.scope['_handle_account_entry_message'](msg))
        self.send.assert_not_awaited()

    async def test_group_chat_never_receives_personal_webapp_launch(self):
        self.assertTrue(await self.scope['_handle_account_entry_message'](self.message('/cabinet', private=False)))
        self.assertNotIn('reply_markup', self.send.call_args.kwargs)

    async def test_reply_keyboard_without_init_data_cannot_write_email_or_create_payment(self):
        for route in ['tg_topup_create', 'tg_subscription_create']:
            with self.subTest(route=route):
                result = await self.scope[route](self.request(''))
                self.assertFalse(result['ok'])
                self.assertEqual(result['error'], 'telegram_auth_required')
                self.assertIn('/cabinet', result['message'])
        self.create.assert_not_awaited()
        self.save_email.assert_not_called()

    async def test_signed_cabinet_defaults_to_bank_and_rejects_all_stale_selections(self):
        bank = self.scope['tbank_payments']
        for route in ['tg_topup_create', 'tg_subscription_create']:
            result = await self.scope[route](self.request(signed_data()))
            self.assertTrue(result['ok'], result)
            fields = bank.create_payment.await_args.kwargs
            self.assertEqual((fields['payment_account'], fields['user_id']), ('tbank', 42))
            bank.create_payment.reset_mock()
            self.save_email.reset_mock()
            for stale in ['legacy', 'new']:
                result = await self.scope[route](self.request(signed_data(), selected=stale))
                self.assertFalse(result['ok'])
            with patch.object(bank, 'checkout_available', return_value=False):
                result = await self.scope[route](self.request(signed_data()))
                self.assertFalse(result['ok'])
                self.assertIn('недоступна', result['message'])
            self.save_email.assert_not_called()
            bank.create_payment.assert_not_awaited()
        self.create.assert_not_awaited()

    async def test_expired_forged_and_other_bot_sessions_still_fail_closed(self):
        for raw in [signed_data(age=90000), signed_data().replace('offline-session', 'forged'),
                    signed_data(token='another-bot')]:
            for route in ['tg_topup_create', 'tg_subscription_create']:
                result = await self.scope[route](self.request(raw))
                self.assertEqual(result['error'], 'telegram_auth_required')
        self.create.assert_not_awaited()
        self.save_email.assert_not_called()

    async def test_disabled_legacy_selection_is_not_silently_reassigned(self):
        result = await self.scope['tg_topup_create'](self.request(signed_data(), selected='legacy'))
        self.assertFalse(result['ok'])
        self.assertEqual(result['error'], 'payment_create_failed')
        self.create.assert_not_awaited()

    async def test_tbank_requires_signed_session_and_uses_server_catalog(self):
        bank = self.scope['tbank_payments']
        bank.checkout_available = lambda: True
        bank.create_payment = AsyncMock(return_value=('tb-id', 'https://pay.tbank.ru/unit'))
        for route in ['tg_topup_create', 'tg_subscription_create']:
            for raw in ['', signed_data(age=90000), signed_data(token='wrong-token')]:
                result = await self.scope[route](self.request(raw, selected='tbank'))
                self.assertEqual(result['error'], 'telegram_auth_required')
        self.save_email.assert_not_called()
        bank.create_payment.assert_not_awaited()
        for route, expected in [('tg_topup_create', (65, 5)), ('tg_subscription_create', (210, 20))]:
            result = await self.scope[route](self.request(signed_data(), selected='tbank'))
            self.assertEqual((result['method'], result['payment_id']), ('tbank', 'tb-id'))
            fields = bank.create_payment.await_args.kwargs
            self.assertEqual((fields['amount_rub'], fields['tokens']), expected)
            self.assertEqual(fields['user_id'], 42)
            self.assertTrue(fields['telegram_checkout'])
            self.assertTrue(fields['return_to_chat'])
            self.assertIsNone(fields['return_url'])
            self.assertEqual(self.send.await_args.args[0], 42)
            self.scope['tbank_chat'].register_message.assert_awaited_with('tb-id', 42, self.send.return_value)
        self.assertEqual(fields['payment_metadata']['plan_code'], 'pulse')
        self.create.assert_not_awaited()

    async def test_bank_form_still_opens_when_chat_receipt_is_unavailable(self):
        bank = self.scope['tbank_payments']
        bank.checkout_available = lambda: True
        bank.create_payment = AsyncMock(return_value=('tb-id', 'https://pay.tbank.ru/unit'))
        self.send.side_effect = TimeoutError()
        result = await self.scope['tg_topup_create'](self.request(signed_data(), selected='tbank'))
        self.assertEqual(result['confirmation_url'], 'https://pay.tbank.ru/unit')
        self.scope['tbank_chat'].register_message.assert_not_awaited()

    async def test_tbank_status_owner_and_no_yookassa_side_effects(self):
        from app.services.tbank_chat import credit_message
        from types import SimpleNamespace
        scope = extract_functions({'tg_yookassa_payment_status'}, self.scope)
        bank = scope['tbank_payments']
        bank.buyer_status = AsyncMock(return_value={'status': 'applied', 'ok': True, 'tokens': 5})
        scope['tbank_chat'].credit_message = credit_message
        scope.update(asyncio=asyncio, Response=lambda **kw: SimpleNamespace(**kw),
                     get_balance=lambda uid: 15, _yookassa_post_apply_side_effects=AsyncMock(),
                     reconcile_yookassa_payment=AsyncMock())
        for raw in ['', signed_data()]:
            request = self.request(raw)
            request.json = AsyncMock(return_value={'uid': 777, 'payment_id': 'tb-id'})
            result = await scope['tg_yookassa_payment_status'](request)
            if raw:
                self.assertEqual(result['balance_tokens'], 15)
                self.assertEqual(result['credit_message'], '✅ Зачислено 5 токенов.\nТеперь на балансе 15 токенов.')
                bank.buyer_status.assert_awaited_once_with('tb-id', 42)
            else:
                self.assertEqual(result.status_code, 403)
                bank.buyer_status.assert_not_awaited()
        scope['_yookassa_post_apply_side_effects'].assert_not_awaited()
        scope['reconcile_yookassa_payment'].assert_not_awaited()

    def test_entry_dispatch_precedes_existing_webapp_and_state_handlers(self):
        source = (ROOT / 'main.py').read_text()
        entry = source.index('if await _handle_account_entry_message(message):')
        partner = source.index('if await _handle_partner_referral_message(message):')
        payout = source.index('# --- Direct Telegram payout commands / deep link ---')
        self.assertLess(entry, partner)
        self.assertLess(partner, payout)
        self.assertLess(entry, source.index('# --- Telegram WebApp -> ordinary bot: partner payout ---'))
        ast.parse(source)

    async def test_user_id_resolution_ignores_client_uid_and_requires_fresh_signed_init_data(self):
        self.assertEqual(self.scope['_tg_user_id_from_request'](self.request(''), {'uid': 777}), 0)
        self.assertEqual(self.scope['_tg_user_id_from_request'](self.request(signed_data(age=90000))), 0)
        self.assertEqual(self.scope['_tg_user_id_from_request'](self.request(signed_data())), 42)

    async def test_account_and_balance_history_reject_unsigned_client_uid(self):
        request = self.request('')
        account = await self.scope['tg_account_info'](request)
        history = await self.scope['tg_balance_history'](request)
        self.assertFalse(account['ok'])
        self.assertEqual(account['error'], 'telegram_auth_required')
        self.assertFalse(history['ok'])
        self.assertEqual(history['error'], 'telegram_auth_required')
        self.scope['ensure_user_row'].assert_not_called()
        self.scope['get_balance_history'].assert_not_called()

    async def test_signed_account_and_history_use_signed_user_not_query_uid(self):
        request = self.request(signed_data())
        account = await self.scope['tg_account_info'](request)
        history = await self.scope['tg_balance_history'](request)
        self.assertTrue(account['ok'])
        self.assertEqual(account['user_id'], 42)
        self.assertEqual(account['balance'], 15)
        self.assertTrue(history['ok'])
        self.assertEqual(history['items'], [{'delta': 5}])
        self.assertEqual(
            [call.args for call in self.scope['ensure_user_row'].call_args_list],
            [(42,), (42,)],
        )
        self.scope['get_balance_history'].assert_called_once_with(42, limit=50)

    async def test_partner_referral_command_shows_personal_site_and_bot_links(self):
        self.assertTrue(await self.scope['_handle_partner_referral_message'](
            self.message('/partner@ExampleBot')
        ))
        self.scope['_tg_account_ref_links_for'].assert_called_once_with(42)
        chat_id, text = self.send.call_args.args[:2]
        self.assertEqual(chat_id, 42)
        self.assertIn('NABABC123', text)
        self.assertIn('https://nabex.ru/?ref=NABABC123', text)
        self.assertIn('https://t.me/NeiroAstraBot?start=ref_NABABC123', text)
        keyboard = self.send.call_args.kwargs['reply_markup']['inline_keyboard']
        self.assertEqual(keyboard[0][0]['url'], 'https://nabex.ru/?ref=NABABC123')
        self.assertEqual(keyboard[0][1]['url'], 'https://t.me/NeiroAstraBot?start=ref_NABABC123')
        self.assertEqual(keyboard[1][0]['text'], '👤 Открыть кабинет')

    async def test_partner_referral_command_is_private_chat_only(self):
        self.assertTrue(await self.scope['_handle_partner_referral_message'](
            self.message('/referral', private=False)
        ))
        self.scope['_tg_account_ref_links_for'].assert_not_called()
        self.assertIn('личном чате', self.send.call_args.args[1])

    async def test_partner_referral_command_does_not_show_broken_fallback_link(self):
        self.scope['_tg_account_ref_links_for'].return_value = ('', '', '')
        self.assertTrue(await self.scope['_handle_partner_referral_message'](
            self.message('🤝 Партнёрка')
        ))
        self.assertIn('не удалось получить', self.send.call_args.args[1].lower())
        self.assertNotIn('?start=42', self.send.call_args.args[1])

    def test_partner_button_is_in_the_main_menu_and_is_navigation(self):
        menu = self.scope['_main_menu_keyboard'](user_id=42)
        self.assertTrue(any(
            button.get('text') == '🤝 Партнёрка'
            for row in menu['keyboard'] for button in row
        ))
        source = (ROOT / 'main.py').read_text(encoding='utf-8')
        self.assertIn('"🤝 партнёрка"', source)
        self.assertIn('"/partner"', source)

    def test_referral_profile_failure_never_builds_numeric_fallback(self):
        source = (ROOT / 'main.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        node = next(
            item for item in ast.walk(tree)
            if isinstance(item, ast.FunctionDef) and item.name == '_tg_account_ref_links_for'
        )
        scope = {
            'Tuple': Tuple,
            'urllib': urllib,
            '_resolve_partner_referred_user_id': lambda uid: uid,
            'ensure_partner_profile': Mock(side_effect=RuntimeError('offline')),
            'NABEX_PUBLIC_SITE_URL': 'https://nabex.ru',
            'NABEX_PARTNER_TELEGRAM_LINK_BASE': 'https://t.me',
            'NABEX_PARTNER_BOT_USERNAME': 'NeiroAstraBot',
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'main.py', 'exec'), scope)
        self.assertEqual(scope['_tg_account_ref_links_for'](42), ('', '', ''))

@unittest.skipUnless(os.getenv('NABEX_TEST_REDIS_URL'), 'requires the isolated GitHub Actions Redis service')
class TelegramUpdateQueueIdempotencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis

        self.redis = Redis.from_url(os.environ['NABEX_TEST_REDIS_URL'], decode_responses=True)
        self.queue_name = f'tg_update_test_{uuid4().hex}'
        self.keys = tg_update_queue._keys(self.queue_name)
        self.job_ids = []
        self.redis_patch = patch.object(
            tg_update_queue,
            'get_redis',
            new=AsyncMock(return_value=self.redis),
        )
        self.redis_patch.start()
        await self.redis.ping()

    async def asyncTearDown(self):
        if getattr(self, 'redis', None) is not None:
            cleanup_keys = list(self.keys.values())
            cleanup_keys.extend(
                f"{self.keys['completed']}:{job_id}" for job_id in self.job_ids
            )
            await self.redis.delete(*cleanup_keys)
        if getattr(self, 'redis_patch', None) is not None:
            self.redis_patch.stop()
        if getattr(self, 'redis', None) is not None:
            await self.redis.aclose()

    def make_job(self, update_id, text):
        job_id = f'tg_update:{update_id}'
        self.job_ids.append(job_id)
        return {
            'job_id': job_id,
            'update_id': update_id,
            'update': {'message': {'text': text}},
        }

    async def test_successful_ack_suppresses_same_update_id_after_job_is_deleted(self):
        job = self.make_job(10001, 'original')
        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)

        leased = await tg_update_queue.dequeue_tg_update_job(
            timeout_sec=0.2, queue_name=self.queue_name
        )
        self.assertIsNotNone(leased)
        await tg_update_queue.ack_tg_update_job(
            leased['_queue_job_id'], queue_name=self.queue_name
        )

        # Simulate Telegram retrying the same update after the original ACK.
        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)
        stats = await tg_update_queue.get_tg_update_queue_stats(queue_name=self.queue_name)

        self.assertEqual(stats['ready'], 0)
        self.assertEqual(stats['processing'], 0)
        self.assertEqual(stats['stored_jobs'], 0)
        completed_key = f"{self.keys['completed']}:{job['job_id']}"
        self.assertGreater(await self.redis.ttl(completed_key), 0)

    async def test_active_duplicate_does_not_add_or_overwrite_the_accepted_payload(self):
        original = self.make_job(10002, 'original payload')
        duplicate = {
            **original,
            'update': {'message': {'text': 'replayed payload'}},
        }
        await tg_update_queue.enqueue_tg_update_job(original, queue_name=self.queue_name)
        await tg_update_queue.enqueue_tg_update_job(duplicate, queue_name=self.queue_name)

        first = await tg_update_queue.dequeue_tg_update_job(
            timeout_sec=0.2, queue_name=self.queue_name
        )
        self.assertEqual(first['update']['message']['text'], 'original payload')

        outcome = await tg_update_queue.fail_tg_update_job(
            first, error='temporary failure', max_attempts=3, queue_name=self.queue_name
        )
        self.assertEqual(outcome, 'retry')
        await tg_update_queue.enqueue_tg_update_job(duplicate, queue_name=self.queue_name)

        stats = await tg_update_queue.get_tg_update_queue_stats(queue_name=self.queue_name)
        self.assertEqual(stats['ready'], 1)
        second = await tg_update_queue.dequeue_tg_update_job(
            timeout_sec=0.2, queue_name=self.queue_name
        )
        self.assertEqual(second['update']['message']['text'], 'original payload')
        self.assertEqual(second['_attempt'], 2)

    async def test_terminal_dead_letter_suppresses_later_webhook_replay(self):
        job = self.make_job(10003, 'will fail')
        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)
        leased = await tg_update_queue.dequeue_tg_update_job(
            timeout_sec=0.2, queue_name=self.queue_name
        )
        outcome = await tg_update_queue.fail_tg_update_job(
            leased, error='terminal failure', max_attempts=1, queue_name=self.queue_name
        )
        self.assertEqual(outcome, 'dead')

        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)
        stats = await tg_update_queue.get_tg_update_queue_stats(queue_name=self.queue_name)
        self.assertEqual(stats['ready'], 0)
        self.assertEqual(stats['dead'], 1)
        self.assertEqual(stats['stored_jobs'], 0)

    async def test_stale_terminal_job_is_also_marked_completed(self):
        job = self.make_job(10004, 'stale job')
        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)
        leased = await tg_update_queue.dequeue_tg_update_job(
            timeout_sec=0.2, queue_name=self.queue_name
        )
        await self.redis.zadd(
            self.keys['processing'],
            {leased['_queue_job_id']: time.time() - 120},
        )

        result = await tg_update_queue.requeue_stale_tg_updates(
            stale_after_sec=60, max_attempts=1, queue_name=self.queue_name
        )
        self.assertEqual(result, {'requeued': 0, 'dead': 1})

        await tg_update_queue.enqueue_tg_update_job(job, queue_name=self.queue_name)
        stats = await tg_update_queue.get_tg_update_queue_stats(queue_name=self.queue_name)
        self.assertEqual(stats['ready'], 0)
        self.assertEqual(stats['dead'], 1)
        self.assertEqual(stats['stored_jobs'], 0)


if __name__ == '__main__':
    unittest.main()
