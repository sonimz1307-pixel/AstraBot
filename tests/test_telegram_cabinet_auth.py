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
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, Mock, patch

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
            'tg_topup_create', 'tg_subscription_create', '_handle_account_entry_message',
            '_main_menu_keyboard',
        }, dict(
            Any=Any, Dict=Dict, Optional=Optional, Request=object, asyncio=asyncio, logging=logging,
            urllib=urllib, json=json, time=time, hmac=hmac, hashlib=hashlib,
            TELEGRAM_BOT_TOKEN=TOKEN, WEBAPP_ACCOUNT_URL='https://app.example.invalid/webapp/account',
            WEBAPP_KLING_URL='https://app.example.invalid/webapp/kling',
            WEBAPP_MUSIC_URL='https://app.example.invalid/webapp/music',
            WEBAPP_PROMPTS_URL='https://app.example.invalid/webapp/prompts',
            _with_uid=lambda url, uid: url + '?' + urllib.parse.urlencode({'uid': uid}),
            _telegram_message_text=lambda message: message.get('text', ''),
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

    def test_request_identity_requires_fresh_signed_init_data_and_ignores_client_uid(self):
        resolve = self.scope['_tg_user_id_from_request']
        self.assertEqual(resolve(self.request(signed_data(uid=42))), 42)
        self.assertEqual(resolve(self.request('')), 0)
        self.assertEqual(resolve(self.request(signed_data(age=90000))), 0)
        self.assertEqual(resolve(self.request(signed_data().replace('offline-session', 'forged'))), 0)
        self.assertEqual(resolve(self.request(signed_data(token='another-bot'))), 0)

    def test_request_identity_never_falls_back_to_query_or_body_user_id(self):
        resolve = self.scope['_tg_user_id_from_request']
        request = self.request('')
        self.assertEqual(request.query_params['uid'], '777')
        self.assertEqual(resolve(request, {'uid': 888, 'user_id': 999}), 0)

    async def test_partner_dashboard_requires_signed_identity_and_scopes_to_telegram_user(self):
        dashboard = {
            'ok': True,
            'stats': {
                'total_referrals': 12, 'paid_referrals': 4,
                'earned_total_rub': 1250, 'available_balance_rub': 900,
                'pending_payout_balance_rub': 100, 'paid_total_rub': 250,
                'min_payout_rub': 1000,
            },
            'referrals': [{'label': 'Реферал #123456', 'source': 'telegram',
                           'created_at': '2026-12-01T10:00:00Z', 'first_paid_at': None,
                           'paid': False, 'referred_user_id': 123456}],
            'commissions': [{'referral_label': 'Реферал #123456',
                             'payment_provider': 'tbank', 'payment_amount_rub': 500,
                             'commission_percent': 10, 'commission_amount_rub': 50,
                             'status': 'approved', 'created_at': '2026-12-02T10:00:00Z',
                             'referred_user_id': 123456}],
            'payouts': [{'amount_rub': 1000, 'status': 'paid',
                         'created_at': '2026-12-03T10:00:00Z',
                         'paid_at': '2026-12-04T10:00:00Z',
                         'rejected_at': None, 'card_last4': '1234',
                         'card_holder_name': 'Private Name', 'admin_note': 'private'}],
        }
        get_dashboard = Mock(return_value=dashboard)
        scope = extract_functions({'tg_partner_dashboard'}, {
            'Request': object, 'PartnerProgramError': type('PartnerProgramError', (Exception,), {}),
            '_tg_user_id_from_request': lambda request: 0 if not request.headers.get('X-Telegram-Init-Data') else 42,
            '_resolve_partner_referred_user_id': lambda uid: uid + 1000,
            'get_partner_dashboard_readonly': get_dashboard,
            '_money_rub_for_tg': lambda value: round(float(value or 0), 2),
            'logging': logging,
        })
        denied = await scope['tg_partner_dashboard'](types.SimpleNamespace(headers={'X-Telegram-Init-Data': ''}))
        self.assertFalse(denied['ok'])
        get_dashboard.assert_not_called()

        allowed = await scope['tg_partner_dashboard'](
            types.SimpleNamespace(headers={'X-Telegram-Init-Data': signed_data()})
        )
        self.assertTrue(allowed['ok'])
        get_dashboard.assert_called_once_with(1042)
        self.assertEqual(allowed['stats']['total_referrals'], 12)
        self.assertEqual(allowed['stats']['paid_referrals'], 4)
        self.assertEqual(allowed['commissions'][0]['commission_amount_rub'], 50)
        self.assertNotIn('referred_user_id', allowed['referrals'][0])
        self.assertNotIn('card_last4', allowed['payouts'][0])
        self.assertNotIn('card_holder_name', allowed['payouts'][0])
        self.assertNotIn('admin_note', allowed['payouts'][0])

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
        self.assertLess(entry, source.index('# --- Telegram WebApp -> ordinary bot: partner payout ---'))
        ast.parse(source)


if __name__ == '__main__':
    unittest.main()
