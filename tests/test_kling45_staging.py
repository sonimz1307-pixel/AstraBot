import asyncio
import json
import os
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from kling45_first_attempt import FirstAttemptRejected, reserve_first_attempt, reserve_generation
from kling45_staging import Store, make_app, validate_environment
from kling45_staging_limit import StagingPilotLimit
from kling45_staging_pilot import Pilot


class FixturePilotTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_billable_attempt_reservation_survives_handler_restart(self):
        state = {}
        def reserve(key, request_id, *, nx):
            self.assertTrue(nx)
            if key in state:
                return False
            state[key] = request_id
            return True

        website = SimpleNamespace(set=AsyncMock(side_effect=reserve))
        restarted_bot = SimpleNamespace(set=AsyncMock(side_effect=reserve))
        budget = dict(duration=5, resolution='480p', max_tokens=5)
        with patch.dict(os.environ, {'KLING45_PILOT_TELEGRAM_ID': '101'}):
            with self.assertRaises(FirstAttemptRejected) as outsider:
                await reserve_first_attempt(website, 202, 'outsider', **budget)
            self.assertEqual(outsider.exception.status, 403)
            with self.assertRaises(FirstAttemptRejected) as over_limit:
                await reserve_first_attempt(website, 101, 'expensive', **{**budget, 'max_tokens': 6})
            self.assertEqual(over_limit.exception.status, 400)
            website.set.assert_not_awaited()
            await reserve_first_attempt(website, 101, 'workspace-attempt', **budget)
            with self.assertRaises(FirstAttemptRejected) as second:
                await reserve_first_attempt(restarted_bot, 101, 'telegram-attempt', **budget)
            self.assertEqual(second.exception.status, 409)
            self.assertEqual(list(state.values()), ['workspace-attempt'])

    async def test_public_daily_reservation_is_shared_by_account(self):
        state = {}

        def reserve(key, request_id, *, nx, ex):
            self.assertTrue(nx)
            self.assertEqual(ex, 86400)
            return state.setdefault(key, request_id) == request_id

        site = SimpleNamespace(set=AsyncMock(side_effect=reserve))
        bot = SimpleNamespace(set=AsyncMock(side_effect=reserve))
        quote = dict(duration=5, resolution='480p', max_tokens=5)
        hd_quote = dict(duration=5, resolution='1080p', max_tokens=20)
        with patch.dict(os.environ, {'KLING45_PUBLIC_ENABLED': '1', 'KLING45_1080P_ENABLED': '0'}):
            with self.assertRaises(FirstAttemptRejected) as disabled:
                await reserve_generation(site, None, 100, 'hd-disabled', **hd_quote)
            self.assertEqual(disabled.exception.status, 400)
        with patch.dict(os.environ, {'KLING45_PUBLIC_ENABLED': '1', 'KLING45_1080P_ENABLED': '1'}):
            with self.assertRaises(FirstAttemptRejected) as over_limit:
                await reserve_generation(site, None, 100, 'wrong-hd-quote', **{**hd_quote, 'max_tokens': 5})
            self.assertEqual(over_limit.exception.status, 400)
            site.set.assert_not_awaited()
            await reserve_generation(site, None, 100, 'site', **hd_quote)
            with self.assertRaises(FirstAttemptRejected) as repeat:
                await reserve_generation(bot, 200, 100, 'bot', **quote)
            self.assertEqual(repeat.exception.status, 409)
            await reserve_generation(bot, 300, 300, 'other-account', **quote)
            with self.assertRaises(FirstAttemptRejected) as reverse_repeat:
                await reserve_generation(site, None, 300, 'second-site', **hd_quote)
            self.assertEqual(reverse_repeat.exception.status, 409)
        self.assertEqual(set(state.values()), {'site', 'other-account'})

    async def test_site_and_telegram_share_one_zero_spend_staging_slot(self):
        state = {}
        redis = Mock()
        def reserve(key, value, *, nx, ex):
            self.assertTrue(nx)
            self.assertEqual(ex, 30)
            if key in state:
                return False
            state[key] = value
            return True
        def release(script, count, key, attempt):
            if state.get(key) == attempt:
                state.pop(key)
        redis.set.side_effect = reserve
        redis.eval.side_effect = release
        store = SimpleNamespace(account_id=101, redis=redis, key=lambda group, key: f'{group}:{key}')
        limit = StagingPilotLimit(store)
        entered, finish = asyncio.Event(), asyncio.Event()
        async def hold():
            entered.set()
            await finish.wait()
        limit.simulate = hold
        pilot = Pilot(store, staging_limit=limit)
        sent = []
        async def send(method, *, data):
            sent.append(data['text'])
        def message(user):
            return {'text': '/kling45_pilot', 'from': {'id': user},
                    'chat': {'id': user, 'type': 'private'}}
        await pilot.command(send, message(202))
        self.assertIn('запрещён', sent.pop())
        self.assertEqual((await limit.submit(101, resolution='1080p'))[0], 400)
        self.assertEqual((await limit.submit(101, duration=6))[0], 400)
        self.assertEqual((await limit.submit(101, max_tokens=6))[0], 400)
        self.assertFalse(state)
        bot = asyncio.create_task(pilot.command(send, message(101)))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual((await limit.submit(101))[0], 409)
        finally:
            finish.set()
            await bot
        self.assertIn('Списано 0', sent.pop())
        self.assertFalse(state)
        self.assertEqual((await limit.submit(101))[0], 200)

    async def test_working_bot_delivers_mp4_and_single_use_link_only_to_owner(self):
        grants = {}
        redis = Mock()
        redis.set.side_effect = lambda key, value, ex: grants.update({key: value})
        redis.get.side_effect = grants.get
        redis.getdel.side_effect = lambda key: grants.pop(key, None)
        store = SimpleNamespace(account_id=101, redis=redis, key=lambda group, key: f'{group}:{key}')
        origin = 'https://nabex.ru'
        path = '/api/workspace/kling45-pilot'
        pilot = Pilot(store, origin=origin, path=path, bot_name='NeiroAstraBot')
        sent = []

        async def send(method, *, data, files=None):
            sent.append((method, data))
            if files:
                self.assertIn(b'ftyp', files['video'][1].read(32))

        for user in (202, 101):
            await pilot.command(send, {'text': '/kling45', 'from': {'id': user},
                                       'chat': {'id': user, 'type': 'private'}})
            if user == 202:
                self.assertEqual(len(sent), 1)
                self.assertIn('запрещён', sent[0][1]['text'])
                self.assertFalse(grants)
        self.assertEqual([method for method, _ in sent], ['sendMessage', 'sendVideo', 'sendMessage'])
        link = sent[-1][1]['text'].splitlines()[-1]
        self.assertTrue(link.startswith(origin + path + '#'))
        code = {'code': link.split('#', 1)[1]}
        app = FastAPI()
        pilot.mount(app)
        with TestClient(app, base_url=origin) as owner, TestClient(app, base_url=origin) as visitor:
            self.assertEqual(visitor.get(path + '/video').status_code, 403)
            response = owner.post(path + '/session', json=code, headers={'Origin': origin})
            self.assertEqual(response.status_code, 204)
            self.assertIn('HttpOnly', response.headers['set-cookie'])
            self.assertIn(b'ftyp', owner.get(path + '/video').content[:32])
            self.assertEqual(visitor.post(path + '/session', json=code,
                                          headers={'Origin': origin}).status_code, 403)


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kling45-test-')
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'stage.sqlite3')
        self.client = TestClient(make_app(self.store, verify_env=False))
        self.fields = {'provider': 'kling45', 'client_request_id': 'staging-request-001',
                       'mode': 'text_to_video', 'prompt': 'A synthetic scene',
                       'resolution': '1080p', 'duration': 5, 'max_tokens': 20}

    def enqueue(self, **changes):
        fields = {**self.fields, **changes}
        response = self.client.post('/api/workspace/video/run', json=fields)
        self.assertEqual(response.status_code, 200, response.text)
        generation = response.json()['generation_id']
        report = self.client.get('/staging/report/' + generation).json()
        return generation, report['jobs'][0]['id']

    def tick(self, job, scenario='success'):
        result = self.client.post('/staging/process/' + job, json={'scenario': scenario})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def report(self, generation):
        return self.client.get('/staging/report/' + generation).json()

    def test_success_duplicate_submit_and_download(self):
        generation, job = self.enqueue()
        self.assertEqual(self.tick(job)['status'], 'completed')
        again, same_job = self.enqueue()
        self.assertEqual((again, same_job), (generation, job))
        self.tick(job)
        report = self.report(generation)
        self.assertEqual(report['provider_creates'], 1)
        self.assertEqual(report['ledger'], [{'amount': 20, 'refunded': 0}])
        download = self.client.get(report['generation']['download_url'])
        self.assertEqual(download.status_code, 200)
        self.assertIn(b'ftyp', download.content[:32])
        with closing(self.store.db()) as db:
            payload = json.loads(db.execute('SELECT payload FROM provider_tasks').fetchone()['payload'])
        self.assertEqual(payload['input']['resolution'], '1080p')
        self.assertEqual(str(payload['input']['duration']), '5')

    def test_failure_refunds_once_on_replayed_processing(self):
        generation, job = self.enqueue()
        self.assertEqual(self.tick(job, 'failed')['status'], 'failed')
        self.tick(job, 'failed')
        report = self.report(generation)
        self.assertEqual(report['ledger'], [{'amount': 20, 'refunded': 1}])
        self.assertEqual(report['provider_creates'], 1)
        self.assertEqual(self.store.balance(1001), 100000)

    def test_new_worker_resumes_saved_task_without_second_submit(self):
        generation, job = self.enqueue()
        self.assertEqual(self.tick(job, 'pause_once')['status'], 'pending')
        self.assertTrue(self.report(generation)['jobs'][0]['task'])
        # Each HTTP tick constructs a new worker against the durable SQLite state.
        self.assertEqual(self.tick(job)['status'], 'completed')
        self.assertEqual(self.report(generation)['provider_creates'], 1)

    def test_accepted_task_with_lost_reply_is_not_resubmitted_or_refunded(self):
        generation, job = self.enqueue()
        self.assertEqual(self.tick(job, 'accepted_lost_reply')['status'], 'pending')
        self.assertEqual(self.tick(job)['status'], 'needs_reconciliation')
        report = self.report(generation)
        self.assertEqual(report['provider_creates'], 1)
        self.assertEqual(report['ledger'], [{'amount': 20, 'refunded': 0}])

    def test_image_to_video_accepts_empty_prompt_and_preserves_both_frames(self):
        generation, job = self.enqueue(mode='image_to_video', prompt='',
                                       first_frame_url='https://fixtures.example.invalid/first.png',
                                       last_frame_url='https://fixtures.example.invalid/last.png')
        self.tick(job)
        with closing(self.store.db()) as db:
            payload = json.loads(db.execute('SELECT payload FROM provider_tasks').fetchone()['payload'])
        self.assertEqual(payload['model'], 'kling-4.5-preview/image-to-video')
        self.assertEqual(payload['input']['first_frame_url'], 'https://fixtures.example.invalid/first.png')
        self.assertNotIn('aspect_ratio', payload['input'])

    def test_invalid_inputs_are_rejected_before_ledger_or_queue(self):
        for patch in [{'duration': 46}, {'duration': 5.5}, {'resolution': '4k'}, {'max_tokens': 1},
                      {'client_request_id': ''}, {'mode': 'image_to_video'}, {'prompt': ''}]:
            with self.subTest(patch=patch):
                response = self.client.post('/api/workspace/video/run', json={**self.fields, **patch})
                self.assertEqual(response.status_code, 400, response.text)
        with closing(self.store.db()) as db:
            for table in ['ledger', 'jobs', 'generations', 'provider_tasks']:
                self.assertEqual(db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_staging_refuses_external_connections_and_paid_switches(self):
        validate_environment({'KLING45_STAGING_ONLY': '1'})
        for key, value in [('KIE_API_TOKEN', 'not-a-real-key'), ('SUPABASE_URL', 'https://example.invalid'),
                           ('REDIS_URL', 'redis://example.invalid'), ('KLING45_TG_ENABLED', '1'),
                           ('KLING45_WORKSPACE_GENERATION_ENABLED', '1')]:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                validate_environment({'KLING45_STAGING_ONLY': '1', key: value})
        with self.assertRaises(RuntimeError):
            validate_environment({})


if __name__ == '__main__':
    unittest.main()
