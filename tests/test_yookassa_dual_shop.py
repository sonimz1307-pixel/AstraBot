"""Offline migration checks; provider HTTP and database transactions are simulated.

Run: python -m unittest discover -s tests -p 'test_yookassa_dual_shop.py' -v
No credentials, paid operations, network access or external packages are needed.
"""
import ast
import asyncio
import base64
import copy
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import threading
import time
import types
import unittest
import urllib.parse
from unittest.mock import AsyncMock, Mock, patch
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# Block real services at the import boundary, even on a configured developer host.
db = types.ModuleType('billing_db')
db.supabase = None
db.resolve_billing_user_id = lambda uid: uid
plans = types.ModuleType('subscriptions_db')
plans.get_subscription_plan = lambda code: {'duration_days': 30}
http = types.ModuleType('httpx')
http.AsyncClient = Mock(side_effect=AssertionError('Unexpected network access'))
with patch.dict(sys.modules, billing_db=db, subscriptions_db=plans, httpx=http):
    import yookassa_accounts as accounts
    import yookassa_flow as flow
    import yookassa_recovery as recovery
    import yookassa_store as store

# Also cover lazy imports made while checking linked tester identities.
_service_boundary = patch.dict(sys.modules, billing_db=db, subscriptions_db=plans, httpx=http)


def setUpModule():
    _service_boundary.start()


def tearDownModule():
    _service_boundary.stop()


ENV = {
    'YOOKASSA_SHOP_ID': '10001', 'YOOKASSA_SECRET_KEY': 'live_fake_old',
    'YOOKASSA_NEW_SHOP_ID': '1485446', 'YOOKASSA_NEW_SECRET_KEY': 'live_fake_new',
    'YOOKASSA_NEW_TAX_SYSTEM_CODE': '2', 'YOOKASSA_NEW_VAT_CODE': '1',
    'YOOKASSA_NEW_MODE': 'testers', 'YOOKASSA_NEW_TEST_USER_IDS': '42',
}


def provider(account='new', pid='payment-1', **changes):
    result = {
        'id': pid, 'status': 'succeeded', 'paid': True, 'test': False,
        'recipient': {'account_id': accounts.get_shop(account).shop_id},
        'amount': {'value': '100.00', 'currency': 'RUB'},
        'metadata': {'user_id': 42, 'tokens': 10, 'payment_type': 'topup', **accounts.get_shop(account).metadata()},
        'confirmation': {'confirmation_url': 'https://checkout.example.invalid/pay'},
    }
    result.update(changes)
    return result


def row(account='new', **changes):
    result = {
        'payment_id': 'payment-1', 'user_id': 42, 'tokens': 10, 'amount_rub': 100,
        'payment_type': 'topup', 'plan_code': '', 'duration_days': 0, 'state': 'pending',
        'metadata': accounts.get_shop(account).metadata(),
    }
    result.update(changes)
    return result


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True); self.env.start(); self.addCleanup(self.env.stop)

    def test_default_off_does_not_expose_new_shop(self):
        os.environ.pop('YOOKASSA_NEW_MODE')
        self.assertEqual([m['id'] for m in accounts.payment_methods(42, authenticated=True)['methods']], ['legacy'])

    def test_testers_require_authenticated_identity(self):
        self.assertEqual(len(accounts.payment_methods(42, authenticated=True)['methods']), 2)
        self.assertEqual(len(accounts.payment_methods(42, authenticated=False)['methods']), 1)
        self.assertEqual(len(accounts.payment_methods(43, authenticated=True)['methods']), 1)
        with self.assertRaises(ValueError): accounts.checkout_shop('new', 42, authenticated=False)

    def test_authenticated_linked_account_can_be_tester(self):
        with patch.dict(sys.modules, billing_db=db), patch.object(db, 'resolve_billing_user_id', return_value=42):
            self.assertEqual(accounts.checkout_shop('new', 500, authenticated=True).account, 'new')

    def test_switch_and_rollback_keep_legacy_credentials(self):
        os.environ.update(YOOKASSA_NEW_MODE='all', YOOKASSA_DEFAULT_ACCOUNT='new', YOOKASSA_LEGACY_CHECKOUT_ENABLED='false')
        self.assertEqual(accounts.checkout_shop(None, 77, authenticated=True).account, 'new')
        with self.assertRaises(ValueError): accounts.checkout_shop('legacy', 77, authenticated=True)
        accounts.get_shop('legacy').require_credentials()
        os.environ.update(YOOKASSA_NEW_MODE='off', YOOKASSA_DEFAULT_ACCOUNT='legacy', YOOKASSA_LEGACY_CHECKOUT_ENABLED='true')
        self.assertEqual(accounts.checkout_shop(None, 77, authenticated=True).account, 'legacy')
        accounts.get_shop('new').require_credentials()

    def test_tax_settings_independent_and_explicit_for_new(self):
        os.environ['YOOKASSA_TAX_SYSTEM_CODE'] = ''
        self.assertEqual(accounts.get_shop('legacy').tax_system_code(), 6)
        self.assertEqual(accounts.get_shop('new').tax_system_code(), 2)
        self.assertEqual(accounts.get_shop('new').vat_code(), 1)
        os.environ.pop('YOOKASSA_NEW_TAX_SYSTEM_CODE')
        with self.assertRaises(RuntimeError): accounts.get_shop('new').tax_system_code()
        self.assertEqual(accounts.get_shop('legacy').tax_system_code(), 6)

    def test_bad_account_equal_shops_and_test_keys_rejected(self):
        with self.assertRaises(ValueError): accounts.get_shop('unknown')
        os.environ['YOOKASSA_NEW_SHOP_ID'] = '10001'
        with self.assertRaises(RuntimeError): accounts.checkout_shop('new', 42, authenticated=True)
        os.environ['YOOKASSA_NEW_SHOP_ID'] = '1485446'
        os.environ['YOOKASSA_NEW_SECRET_KEY'] = 'test_fake'
        with self.assertRaises(RuntimeError): accounts.checkout_shop('new', 42, authenticated=True)


class FlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True); self.env.start(); self.addCleanup(self.env.stop)

    async def test_create_both_shops_sends_correct_auth_receipt_and_durable_metadata(self):
        for name, tax in [('legacy', 6), ('new', 2)]:
            with self.subTest(account=name):
                response = Mock(status_code=200); response.json.return_value = provider(name)
                client = AsyncMock(); client.__aenter__.return_value = client; client.post.return_value = response
                with patch.object(flow.httpx, 'AsyncClient', return_value=client), patch.object(flow, 'record_yookassa_payment_intent') as save:
                    result = await flow.create_yookassa_payment(amount_rub=100, description='Test', user_id=42, tokens=10,
                        customer_email='tester@example.invalid', payment_account=name, authenticated_user=True,
                        payment_metadata={'yookassa_account': 'evil', 'product_id': 'other'}, idempotence_key='stable-order')
                body = client.post.call_args.kwargs['json']; headers = client.post.call_args.kwargs['headers']
                self.assertEqual(base64.b64decode(headers['Authorization'].split()[1]).decode(),
                    accounts.get_shop(name).shop_id + ':' + accounts.get_shop(name).secret_key)
                self.assertEqual(headers['Idempotence-Key'], 'stable-order')
                self.assertEqual(body['receipt']['tax_system_code'], tax)
                self.assertEqual(body['receipt']['items'][0]['vat_code'], 1)
                self.assertEqual(body['metadata']['yookassa_account'], name)
                self.assertEqual(body['metadata']['product_id'], 'nabex')
                self.assertEqual(save.call_args.kwargs['metadata']['yookassa_shop_id'], accounts.get_shop(name).shop_id)
                self.assertEqual(result[0], 'payment-1')

    async def test_unauthorized_new_checkout_never_contacts_provider(self):
        with patch.object(flow.httpx, 'AsyncClient') as client:
            with self.assertRaises(ValueError):
                await flow.create_yookassa_payment(amount_rub=100, description='Test', user_id=42, tokens=10,
                    customer_email='test@example.invalid', payment_account='new', authenticated_user=False)
            client.assert_not_called()

    async def test_no_confirmation_link_returned_when_durable_save_fails(self):
        response = Mock(status_code=200); response.json.return_value = provider()
        client = AsyncMock(); client.__aenter__.return_value = client; client.post.return_value = response
        with patch.object(flow.httpx, 'AsyncClient', return_value=client), patch.object(flow, 'record_yookassa_payment_intent', side_effect=RuntimeError('db unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'recovery state was not saved'):
                await flow.create_yookassa_payment(amount_rub=100, description='Test', user_id=42, tokens=10,
                    customer_email='test@example.invalid', payment_account='new', authenticated_user=True)

    async def test_fetch_uses_original_shop_even_when_checkouts_disabled(self):
        os.environ.update(YOOKASSA_NEW_MODE='off', YOOKASSA_LEGACY_CHECKOUT_ENABLED='false')
        for name in ['legacy', 'new']:
            response = Mock(status_code=200); response.json.return_value = provider(name)
            client = AsyncMock(); client.__aenter__.return_value = client; client.get.return_value = response
            with patch.object(flow.httpx, 'AsyncClient', return_value=client):
                await flow.fetch_yookassa_payment('payment-1', account=name)
            auth = client.get.call_args.kwargs['headers']['Authorization']
            self.assertTrue(base64.b64decode(auth.split()[1]).decode().startswith(accounts.get_shop(name).shop_id + ':'))


    async def test_fetch_refund_uses_originating_shop_and_validates_identity(self):
        for name in ['legacy', 'new']:
            shop = accounts.get_shop(name)
            refund_response = Mock(status_code=200)
            refund_response.json.return_value = {
                'id': 'refund-1', 'payment_id': 'payment-1',
                'status': 'succeeded', 'amount': {'value': '25.00', 'currency': 'RUB'},
            }
            payment_response = Mock(status_code=200)
            payment_response.json.return_value = {
                'id': 'payment-1', 'test': False, 'paid': True, 'status': 'succeeded',
                'recipient': {'account_id': shop.shop_id},
                'amount': {'value': '100.00', 'currency': 'RUB'},
                'metadata': shop.metadata(),
            }
            client = AsyncMock(); client.__aenter__.return_value = client
            async def get_side_effect(url, **kwargs):
                return payment_response if "/payments/" in url else refund_response
            client.get.side_effect = get_side_effect
            with patch.object(flow.httpx, 'AsyncClient', return_value=client):
                result = await flow.fetch_yookassa_refund('refund-1', account=name)
            self.assertEqual(result['id'], 'refund-1')
            self.assertIn('/refunds/refund-1', client.get.call_args_list[0].args[0])
            self.assertIn('/payments/payment-1', client.get.call_args_list[1].args[0])
            auth = client.get.call_args.kwargs['headers']['Authorization']
            self.assertTrue(base64.b64decode(auth.split()[1]).decode().startswith(shop.shop_id + ':'))

    async def test_fetch_refund_rejects_provider_id_mismatch(self):
        response = Mock(status_code=200)
        response.json.return_value = {'id': 'another-refund', 'payment_id': 'payment-1'}
        client = AsyncMock(); client.__aenter__.return_value = client; client.get.return_value = response
        with patch.object(flow.httpx, 'AsyncClient', return_value=client):
            with self.assertRaisesRegex(RuntimeError, 'refund id mismatch'):
                await flow.fetch_yookassa_refund('refund-1', account='new')
        client.get.assert_awaited_once()

    async def test_fetch_refund_rejects_missing_origin_payment(self):
        response = Mock(status_code=200)
        response.json.return_value = {'id': 'refund-1'}
        client = AsyncMock(); client.__aenter__.return_value = client; client.get.return_value = response
        with patch.object(flow.httpx, 'AsyncClient', return_value=client):
            with self.assertRaisesRegex(RuntimeError, 'no payment_id'):
                await flow.fetch_yookassa_refund('refund-1', account='new')
        client.get.assert_awaited_once()


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True); self.env.start(); self.addCleanup(self.env.stop)
        self.intent = row(); self.payment = provider(); self.credits = {}; self.applications = set(); self.saved = []
        self.guard = threading.RLock(); self.fail_credit = False
        self.fetch = AsyncMock(side_effect=lambda *a, **kw: copy.deepcopy(self.payment))
        patches = {
            'fetch_yookassa_payment': self.fetch,
            'get_yookassa_payment_intent': self.get_intent,
            'record_yookassa_payment_intent': self.save,
            'claim_yookassa_payment': self.claim,
            'update_yookassa_provider_status': self.status,
            'mark_yookassa_payment_applied': lambda *a, **kw: self.status(None, 'succeeded', state='applied'),
            'release_yookassa_payment': lambda *a: self.status(None, 'succeeded', state='pending'),
            'credit_tokens_once': self.credit,
            'claim_yookassa_subscription_user_lock': lambda *a, **kw: {'claimed': True},
            'release_yookassa_subscription_user_lock': lambda *a: None,
            'apply_yookassa_subscription_once': self.subscription,
        }
        for name, value in patches.items():
            p = patch.object(recovery, name, value); p.start(); self.addCleanup(p.stop)

    def get_intent(self, *args):
        with self.guard: return copy.deepcopy(self.intent)

    def save(self, **kwargs):
        with self.guard:
            self.saved.append(kwargs); self.intent = dict(kwargs, state='pending'); return copy.deepcopy(self.intent)

    def claim(self, *args, **kwargs):
        with self.guard:
            if self.intent['state'] in ['applied', 'processing']: return {'claimed': False}
            self.intent['state'] = 'processing'; return {'claimed': True}

    def status(self, pid, provider_status, *, state):
        with self.guard: self.intent.update(state=state, provider_status=provider_status)

    def credit(self, uid, tokens, **kwargs):
        with self.guard:
            if self.fail_credit: self.fail_credit = False; raise RuntimeError('simulated transient credit failure')
            key = kwargs['ref_id']; fresh = key not in self.credits
            self.credits[key] = tokens
            return {'credited': fresh, 'balance_tokens': sum(self.credits.values())}

    def subscription(self, uid, pid, **kwargs):
        with self.guard:
            fresh = pid not in self.applications; self.applications.add(pid); return {'applied': fresh}

    async def run_payment(self, **kwargs):
        return await recovery.reconcile_yookassa_payment('payment-1', **kwargs)

    async def test_old_untagged_intent_stays_legacy_after_switch(self):
        self.intent = row('legacy', metadata={}); self.payment = provider('legacy')
        self.payment['metadata'] = {'user_id': 42, 'tokens': 10}
        os.environ.update(YOOKASSA_DEFAULT_ACCOUNT='new', YOOKASSA_NEW_MODE='all', YOOKASSA_LEGACY_CHECKOUT_ENABLED='false')
        result = await self.run_payment()
        self.assertEqual(self.fetch.call_args.kwargs['account'], 'legacy')
        self.assertEqual(result['status'], 'applied')
        self.assertIn(str(uuid5(NAMESPACE_URL, 'nabex:yookassa:payment-1')), self.credits)

    async def test_new_intent_completes_after_new_checkout_rollback(self):
        os.environ['YOOKASSA_NEW_MODE'] = 'off'
        self.assertEqual((await self.run_payment())['status'], 'applied')
        self.assertEqual(self.fetch.call_args.kwargs['account'], 'new')

    async def test_duplicate_and_concurrent_notifications_credit_once(self):
        # Simulate webhook, browser return, WebApp and periodic recovery racing
        # for the same payment across independent entry points.
        sources = ['webhook', 'browser_return', 'telegram_webapp', 'reconciler'] * 2
        results = await asyncio.gather(*(
            self.run_payment(source=source) for source in sources
        ))
        result = await self.run_payment(source='browser_return')
        self.assertEqual(sum(self.credits.values()), 10)
        self.assertEqual(len(self.credits), 1)
        self.assertEqual(sum(1 for item in results if item.get('newly_applied')), 1)
        self.assertFalse(result['newly_applied'])

    async def test_wrong_webhook_account_rejected_before_fetch(self):
        with self.assertRaises(RuntimeError): await self.run_payment(expected_account='legacy')
        self.fetch.assert_not_called(); self.assertFalse(self.credits)

    async def test_wrong_customer_rejected_before_fetch(self):
        with self.assertRaises(PermissionError): await self.run_payment(expected_user_id=99)
        self.fetch.assert_not_called(); self.assertFalse(self.credits)

    async def test_test_payments_and_corrupt_proofs_never_credit(self):
        mutations = [
            {'test': True}, {'test': 'false'}, {'test': None}, {'id': 'wrong'},
            {'recipient': {'account_id': '10001'}}, {'recipient': {}},
            {'amount': {'value': '99.00', 'currency': 'RUB'}},
            {'amount': {'value': '100.00', 'currency': 'USD'}}, {'amount': {}},
            {'metadata': dict(self.payment['metadata'], product_id='mamasmile_pro')},
            {'metadata': dict(self.payment['metadata'], yookassa_account='legacy')},
            {'metadata': dict(self.payment['metadata'], tokens=999)},
            {'metadata': dict(self.payment['metadata'], user_id=99)},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.payment = provider(**mutation)
                with self.assertRaises(RuntimeError): await self.run_payment()
                self.assertFalse(self.credits)

    async def test_pending_canceled_and_not_paid_never_credit(self):
        for change, expected in [({'status': 'pending', 'paid': False}, 'pending'), ({'status': 'canceled', 'paid': False}, 'canceled'), ({'paid': 'true'}, 'pending')]:
            self.intent = row(); self.payment = provider(**change)
            self.assertEqual((await self.run_payment())['status'], expected)
            self.assertFalse(self.credits)

    async def test_missing_new_intent_recovers_from_verified_new_webhook(self):
        self.intent = None
        result = await self.run_payment(expected_account='new')
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(self.saved[0]['metadata']['yookassa_shop_id'], '1485446')

    async def test_unknown_payment_for_wrong_user_does_not_create_intent(self):
        self.intent = None
        with self.assertRaises(PermissionError): await self.run_payment(expected_account='new', expected_user_id=99)
        self.assertFalse(self.saved)

    async def test_changed_shop_configuration_does_not_rebind_saved_payment(self):
        os.environ['YOOKASSA_NEW_SHOP_ID'] = '999'
        with self.assertRaises(RuntimeError): await self.run_payment()
        self.fetch.assert_not_called()

    async def test_subscription_retry_after_partial_failure_does_not_extend_twice(self):
        self.intent.update(payment_type='subscription', plan_code='spark', duration_days=30)
        self.payment['metadata'].update(payment_type='subscription', plan_code='spark', duration_days=30)
        self.fail_credit = True
        with self.assertRaises(RuntimeError): await self.run_payment()
        self.assertEqual(self.intent['state'], 'pending')
        self.assertEqual((await self.run_payment())['status'], 'applied')
        self.assertEqual(len(self.applications), 1); self.assertEqual(sum(self.credits.values()), 10)

    async def test_subscription_metadata_mismatch_rejected(self):
        self.intent.update(payment_type='subscription', plan_code='spark', duration_days=30)
        self.payment['metadata'].update(payment_type='subscription', plan_code='nexus', duration_days=30)
        with self.assertRaises(RuntimeError): await self.run_payment()
        self.assertFalse(self.applications); self.assertFalse(self.credits)


class StoreTests(unittest.TestCase):
    def test_insert_race_cannot_change_shop_or_purchase(self):
        fake = Mock()
        fake.table.return_value.insert.return_value.execute.side_effect = RuntimeError('duplicate')
        with patch.dict(os.environ, ENV, clear=True):
            existing = row(state='applied')
            values = dict(existing)
            values.pop('state')
            with patch.object(store, 'supabase', fake), patch.object(store, 'get_yookassa_payment_intent', return_value=existing):
                self.assertEqual(store.record_yookassa_payment_intent(**values)['state'], 'applied')
                for key, bad in [('metadata', accounts.get_shop('legacy').metadata()), ('tokens', 20), ('plan_code', 'nexus')]:
                    with self.subTest(key=key), self.assertRaises(RuntimeError):
                        store.record_yookassa_payment_intent(**dict(values, **{key: bad}))


    def test_refund_rpc_is_idempotent_and_does_not_touch_balance(self):
        fake = Mock()
        fake.rpc.return_value.execute.return_value = Mock(data={
            "refund_id": "refund-1", "inserted": True, "status": "succeeded"
        })
        with patch.object(store, "supabase", fake):
            result = store.record_yookassa_refund(
                refund_id="refund-1", payment_id="payment-1",
                shop_account="new", shop_id="1485446", status="succeeded",
                amount="12.50", payment_amount="100.00", currency="RUB",
            )
        self.assertTrue(result["inserted"])
        self.assertEqual(fake.rpc.call_args.args[0], "nabex_upsert_yookassa_refund")
        self.assertEqual(fake.rpc.call_args.args[1]["p_amount"], "12.50")
        self.assertEqual(fake.method_calls[0][0], "rpc")

    def test_refund_rpc_rejects_invalid_amount_and_account(self):
        with patch.object(store, "supabase", Mock()):
            for changes in ({"amount": "-1.00"}, {"amount": "1.001"}, {"shop_account": "other"}):
                values = dict(
                    refund_id="refund-1", payment_id="payment-1", shop_account="legacy",
                    shop_id="10001", status="succeeded", amount="12.50", payment_amount="100.00", currency="RUB",
                )
                values.update(changes)
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    store.record_yookassa_refund(**values)


class RefundReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def test_verified_refund_is_recorded_without_token_balance_mutation(self):
        refund = {
            "id": "refund-1", "payment_id": "payment-1", "status": "succeeded",
            "amount": {"value": "25.00", "currency": "RUB"},
            "created_at": "2026-12-05T10:00:00Z",
        }
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(recovery, "fetch_yookassa_refund", new=AsyncMock(return_value=refund)), \
             patch.object(recovery, "record_yookassa_refund", return_value={
                 "refund_id": "refund-1", "inserted": True, "status": "succeeded"
             }) as record, \
             patch.object(recovery, "credit_tokens_once") as credit:
            result = await recovery.reconcile_yookassa_refund("refund-1", expected_account="new")
        self.assertTrue(result["ok"])
        self.assertFalse(result["token_balance_changed"])
        self.assertEqual(result["shop_account"], "new")
        self.assertEqual(record.call_args.kwargs["shop_id"], "1485446")
        credit.assert_not_called()

    async def test_refund_reconciliation_rejects_non_rub_or_unknown_status(self):
        base = {
            "id": "refund-1", "payment_id": "payment-1", "status": "succeeded",
            "amount": {"value": "25.00", "currency": "USD"},
        }
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(recovery, "fetch_yookassa_refund", new=AsyncMock(return_value=base)), \
             patch.object(recovery, "record_yookassa_refund") as record:
            with self.assertRaisesRegex(RuntimeError, "currency mismatch"):
                await recovery.reconcile_yookassa_refund("refund-1", expected_account="new")
        record.assert_not_called()


def extract_functions(names, scope, filename='main.py'):
    tree = ast.parse((ROOT / filename).read_text())
    selected = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []; selected.append(node)
    exec(compile(ast.Module(body=selected, type_ignores=[]), 'main.py', 'exec'), scope)
    return scope


def with_tg_payments(scope):
    scope.setdefault('tbank_chat', types.SimpleNamespace(attach_button=AsyncMock(), register_message=AsyncMock()))
    scope.setdefault('tbank_payments', types.SimpleNamespace(
        checkout_available=lambda: True,
        create_payment=AsyncMock(return_value=('tb-order', 'https://pay.tbank.ru/unit')),
    ))
    extract_functions({'checkout_options', 'select_checkout_account'}, scope, 'app/services/checkout_options.py')
    return extract_functions({'_tg_create_payment', '_tg_create_cabinet_payment', '_tg_send_pack_payment'}, scope)


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_checkout_routes_forward_authenticated_choice(self):
        from typing import Any, Dict
        class HTTPException(Exception):
            def __init__(self, status_code, detail): self.status_code = status_code; super().__init__(detail)
        scope = extract_functions({'workspace_topup_create', 'workspace_subscription_create'}, dict(
            WorkspaceTopupCreatePayload=object, WorkspaceSubscriptionCreatePayload=object, Dict=Dict, Any=Any, re=__import__('re'), uuid4=lambda: '123e4567-e89b-42d3-a456-426614174000',
            Depends=lambda f: None, get_current_workspace_user=lambda: None, HTTPException=HTTPException,
            ensure_workspace_account_from_claims=lambda user: {'id': 42, 'email': 'test@example.invalid'},
            _workspace_find_topup_pack=lambda tokens: {'tokens': 10, 'rub': 100},
            _workspace_public_subscription_plan=lambda code: {'price_rub': 100, 'tokens': 10, 'duration_days': 30},
            get_current_subscription=lambda uid: {},
        ), 'app/routers/web_workspace_api.py')
        with_tg_payments(scope)
        bank = scope['tbank_payments']
        payload = types.SimpleNamespace(tokens=10, plan_code='spark', return_url=None, payment_account=None)
        with patch.dict(os.environ, ENV, clear=True):
            for name in ['workspace_topup_create', 'workspace_subscription_create']:
                for choice in [None, 'tbank']:
                    payload.payment_account = choice
                    result = await scope[name](payload, user={})
                    self.assertTrue(result['ok'])
                    fields = bank.create_payment.await_args.kwargs
                    self.assertEqual((fields['payment_account'], fields['authenticated_user']), ('tbank', True))
                    self.assertEqual((fields['amount_rub'], fields['tokens']), (100, 10))
                    self.assertEqual(fields.get('payment_metadata', {}).get('plan_code'),
                                     'spark' if name == 'workspace_subscription_create' else None)
                bank.create_payment.reset_mock()
                for choice in ['legacy', 'new', 'stars']:
                    payload.payment_account = choice
                    with self.assertRaises(HTTPException) as error:
                        await scope[name](payload, user={})
                    self.assertEqual(error.exception.status_code, 400)
                with patch.object(bank, 'checkout_available', return_value=False):
                    payload.payment_account = None
                    with self.assertRaises(HTTPException):
                        await scope[name](payload, user={})
                bank.create_payment.assert_not_awaited()

    async def test_checkout_options_only_expose_tbank_to_authenticated_buyers(self):
        scope = with_tg_payments({})
        options = scope['checkout_options']
        with patch.dict(os.environ, dict(ENV, YOOKASSA_NEW_MODE='all'), clear=True):
            result = options(42, authenticated=True)
            self.assertEqual([m['id'] for m in result['methods']], ['tbank'])
            self.assertEqual(result['default'], 'tbank')
            for user_id, authenticated in [(42, False), (0, True)]:
                self.assertEqual(options(user_id, authenticated=authenticated)['methods'], [])
            with patch.object(scope['tbank_payments'], 'checkout_available', return_value=False):
                self.assertEqual(options(42, authenticated=True)['default'], '')
                self.assertEqual(options(42, authenticated=True)['methods'], [])

    async def test_webhook_routing_events_and_independent_secret(self):
        class Response:
            def __init__(self, status_code, content): self.status_code = status_code
        reconcile = AsyncMock(return_value={'status': 'pending'})
        reconcile_refund = AsyncMock(return_value={'ok': True})
        scope = extract_functions({'yookassa_webhook'}, dict(Request=object, os=os, hmac=hmac, Response=Response,
            YOOKASSA_WEBHOOK_REQUIRE_SECRET=True, YOOKASSA_WEBHOOK_SECRET='old-token', ADMIN_IDS=set(),
            reconcile_yookassa_payment=reconcile, reconcile_yookassa_refund=reconcile_refund,
            _yookassa_post_apply_side_effects=AsyncMock()))
        req = types.SimpleNamespace(url=types.SimpleNamespace(path='/api/yookassa/new/webhook'), headers={}, query_params={},
            json=AsyncMock(return_value={'event': 'payment.succeeded', 'object': {'id': 'payment-1'}}))
        with patch.dict(os.environ, ENV, clear=True):
            self.assertTrue((await scope['yookassa_webhook'](req))['ok'])
            self.assertEqual(reconcile.call_args.kwargs['expected_account'], 'new')
            req.json.return_value['event'] = 'payment.canceled'
            await scope['yookassa_webhook'](req); self.assertEqual(reconcile.await_count, 2)
            req.json.return_value['event'] = 'refund.succeeded'
            # Disabled by default: do not acknowledge and lose provider retries
            # before the dedicated refund migration has been applied.
            disabled = await scope['yookassa_webhook'](req)
            self.assertEqual(disabled.status_code, 503)
            reconcile_refund.assert_not_called()
            os.environ['YOOKASSA_REFUNDS_WEBHOOK_ENABLED'] = 'true'
            enabled = await scope['yookassa_webhook'](req)
            self.assertTrue(enabled['ok'])
            reconcile_refund.assert_awaited_once_with('payment-1', expected_account='new')
            self.assertEqual(reconcile.await_count, 2)
            req.url.path = '/api/yookassa/webhook'
            self.assertEqual((await scope['yookassa_webhook'](req)).status_code, 401)
            req.query_params = {'token': 'old-token'}; req.json.return_value['event'] = 'payment.succeeded'
            await scope['yookassa_webhook'](req)
            self.assertEqual(reconcile.call_args.kwargs['expected_account'], 'legacy')
            os.environ['YOOKASSA_NEW_WEBHOOK_SECRET'] = 'new-token'; req.url.path = '/api/yookassa/new/webhook'
            self.assertEqual((await scope['yookassa_webhook'](req)).status_code, 401)
            req.query_params = {'token': 'new-token'}
            self.assertTrue((await scope['yookassa_webhook'](req))['ok'])

    async def test_tg_tester_requires_fresh_signed_data_and_matching_id(self):
        from typing import Optional
        scope = extract_functions({'_verify_telegram_webapp_init_data', '_tg_payment_authenticated'}, dict(
            Request=object, Optional=Optional, urllib=urllib, json=json, time=time, hmac=hmac, hashlib=hashlib,
            TELEGRAM_BOT_TOKEN='fake-bot-token'))
        def signed(uid, timestamp):
            parts = {'auth_date': str(timestamp), 'user': json.dumps({'id': uid})}
            secret = hmac.new(b'WebAppData', b'fake-bot-token', hashlib.sha256).digest()
            parts['hash'] = hmac.new(secret, '\n'.join(f'{k}={v}' for k,v in sorted(parts.items())).encode(), hashlib.sha256).hexdigest()
            return urllib.parse.urlencode(parts)
        req = types.SimpleNamespace(headers={'X-Telegram-Init-Data': signed(42, int(time.time()))})
        self.assertTrue(scope['_tg_payment_authenticated'](req, 42))
        self.assertFalse(scope['_tg_payment_authenticated'](req, 99))
        req.headers['X-Telegram-Init-Data'] = signed(42, int(time.time()) - 90000)
        self.assertFalse(scope['_tg_payment_authenticated'](req, 42))
        req.headers = {}; self.assertFalse(scope['_tg_payment_authenticated'](req, 42))


class NativeTelegramTests(unittest.IsolatedAsyncioTestCase):
    """Run the actual bot payment branches without importing unrelated AI services."""
    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT / 'main.py').read_text())
        nodes = [node for node in ast.walk(tree) if isinstance(node, ast.If)]
        callback = [node for node in nodes if ast.unparse(node.test) == "chat_id and user_id and data.startswith('topup:')"]
        email = [node for node in nodes if ast.unparse(node.test) == "sb_state == 'yk_wait_email' and isinstance(sb_payload, dict)"]
        assert len(callback) == len(email) == 1
        cls.branch_code = []
        for name, node in [('callback', callback[0]), ('email_resume', email[0])]:
            wrapper = ast.parse(f'async def {name}():\n    pass\n')
            wrapper.body[0].body = [copy.deepcopy(node)]
            ast.fix_missing_locations(wrapper)
            cls.branch_code.append(compile(wrapper, 'main.py', 'exec'))

    def setUp(self):
        self.env = patch.dict(os.environ, ENV, clear=True); self.env.start(); self.addCleanup(self.env.stop)
        async def create(**kwargs):
            accounts.checkout_shop(kwargs['payment_account'], kwargs['user_id'], authenticated=kwargs['authenticated_user'])
            return 'payment-1', 'https://checkout.example.invalid/pay'
        self.create = AsyncMock(side_effect=create)
        self.send = AsyncMock()
        self.save_state = Mock()
        self.scope = dict(
            chat_id=42, user_id=42, data='topup:pack:10',
            _find_pack_by_tokens=lambda tokens: {'tokens': 10, 'rub': 100, 'stars': 5},
            _yookassa_enabled=accounts.any_shop_configured, payment_methods=accounts.payment_methods,
            checkout_shop=accounts.checkout_shop, create_yookassa_payment=self.create,
            tg_send_message=self.send, _help_menu_for=lambda uid: {}, _topup_packs_kb=lambda: {},
            sb_get_user_email=Mock(return_value='test@example.invalid'), sb_set_user_state=self.save_state,
            sb_clear_user_state=Mock(), sb_set_user_email=Mock(return_value=True),
            sb_state='yk_wait_email', sb_payload={}, incoming_text='test@example.invalid',
        )
        with_tg_payments(self.scope)
        for code in self.branch_code: exec(code, self.scope)

    async def test_native_checkout_direct_to_bank_and_stale_buttons_rejected(self):
        bank = self.scope['tbank_payments']
        for choice in ['legacy', 'new']:
            self.scope['data'] = f'topup:pack:10:{choice}'
            await self.scope['callback']()
            bank.create_payment.assert_not_awaited()
            self.scope['sb_get_user_email'].assert_not_called()
        for callback in ['topup:pack:10', 'topup:pack:10:tbank']:
            self.scope['data'] = callback
            await self.scope['callback']()
            self.assertIn('Т-Банк', self.send.await_args.args[1])
            attachment = self.scope['tbank_chat'].attach_button.await_args.args
            self.assertEqual(attachment[:3], ('tb-order', 42, self.send.return_value))
            self.assertEqual(attachment[4][0][0]['url'], 'https://pay.tbank.ru/unit')
            self.assertTrue(bank.create_payment.await_args.kwargs['return_to_chat'])
            self.assertEqual(bank.create_payment.await_args.kwargs['amount_rub'], 100)
        self.create.assert_not_awaited()

    async def test_tbank_chat_email_resume_and_disabled_stale_button(self):
        bank = self.scope['tbank_payments']
        bank.checkout_available = lambda: True
        bank.create_payment = AsyncMock(return_value=('tb-order', 'https://pay.tbank.ru/unit'))
        self.scope.update(data='topup:pack:10:tbank')
        self.scope['sb_get_user_email'].return_value = ''
        await self.scope['callback']()
        state = self.save_state.call_args.args[2]
        self.assertEqual(state, {'tokens': 10})
        bank.create_payment.assert_not_awaited()
        self.scope['sb_payload'] = {**state, 'amount_rub': 1}
        await self.scope['email_resume']()
        fields = bank.create_payment.await_args.kwargs
        self.assertEqual((fields['user_id'], fields['amount_rub'], fields['customer_email']),
                         (42, 100, 'test@example.invalid'))
        bank.checkout_available = lambda: False
        os.environ.clear()
        await self.scope['callback']()
        self.assertEqual(bank.create_payment.await_count, 1)
        self.assertIn('недоступна', self.send.call_args.args[1])
        self.create.assert_not_awaited()

    async def test_email_resume_from_old_unpaid_selection_offers_labeled_bank_link(self):
        for old_state in [{'tokens': 10}, {'tokens': 10, 'payment_account': 'legacy'},
                          {'tokens': 10, 'payment_account': 'new'}]:
            self.scope['sb_payload'] = old_state
            await self.scope['email_resume']()
            self.assertIn('Т-Банк', self.send.await_args.args[1])
            self.assertEqual(self.scope['tbank_payments'].create_payment.await_args.kwargs['payment_account'], 'tbank')
        self.assertEqual(self.scope['sb_clear_user_state'].call_count, 3)
        self.create.assert_not_awaited()


class RefundReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "YOOKASSA_SHOP_ID": "10001",
            "YOOKASSA_SECRET_KEY": "live_fake_old",
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    async def test_succeeded_refund_reverses_partner_commission_after_ledger_upsert(self):
        refund = {
            "id": "refund-101",
            "payment_id": "payment-101",
            "status": "succeeded",
            "amount": {"value": "25.00", "currency": "RUB"},
            "_originating_payment_amount": "100.00",
        }
        with patch.object(recovery, "fetch_yookassa_refund", new=AsyncMock(return_value=refund)), patch.object(
            recovery, "record_yookassa_refund", return_value={"refund_id": "refund-101", "status": "succeeded", "inserted": True}
        ) as record, patch.object(
            recovery, "apply_payment_refund", return_value={"ok": True, "reversed_now_rub": 2.5}
        ) as reverse:
            result = await recovery.reconcile_yookassa_refund("refund-101", expected_account="legacy")

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["partner_commission_reversal"]["reversed_now_rub"], 2.5)
        record.assert_called_once()
        reverse.assert_called_once_with(
            payment_provider="yookassa",
            provider_account="10001",
            refund_id="refund-101",
            source_payment_id="payment-101",
            refund_amount_rub="25.00",
            payment_amount_rub="100.00",
            currency="RUB",
            status="succeeded",
            meta={"shop_account": "legacy", "shop_id": "10001"},
        )

    async def test_pending_refund_is_recorded_but_does_not_reverse_commission(self):
        refund = {
            "id": "refund-102",
            "payment_id": "payment-102",
            "status": "pending",
            "amount": {"value": "10.00", "currency": "RUB"},
            "_originating_payment_amount": "100.00",
        }
        with patch.object(recovery, "fetch_yookassa_refund", new=AsyncMock(return_value=refund)), patch.object(
            recovery, "record_yookassa_refund", return_value={"refund_id": "refund-102", "status": "pending", "inserted": True}
        ), patch.object(recovery, "apply_payment_refund") as reverse:
            result = await recovery.reconcile_yookassa_refund("refund-102", expected_account="legacy")
        self.assertIsNone(result["partner_commission_reversal"])
        reverse.assert_not_called()


if __name__ == '__main__': unittest.main()
