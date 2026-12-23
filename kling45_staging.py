"""Isolated HTTP staging: real adapter/runner, mock HTTP provider, synthetic SQLite ledger.

No production imports, secrets, KIE network calls, Telegram messages or real credits.
The SQLite database survives worker recreation, not Render Free service restarts.
"""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse

from kling45_kie import Kling45TaskPendingError
from kling45_runner import run_kling45_task_and_wait
from kling45_workspace import Ports, submit, process


def validate_environment(env=None):
    env = os.environ if env is None else env
    if env.get('KLING45_STAGING_ONLY') != '1':
        raise RuntimeError('Explicit KLING45_STAGING_ONLY=1 required')
    for key in ['KIE_API_TOKEN', 'KIE_API_KEY', 'KIE_TOKEN', 'KIE_AI_API_KEY', 'SUPABASE_URL', 'SUPABASE_SERVICE_KEY',
                'SUPABASE_SERVICE_ROLE_KEY', 'DATABASE_URL', 'REDIS_URL', 'BOT_TOKEN', 'TELEGRAM_BOT_TOKEN']:
        if env.get(key):
            raise RuntimeError('Staging refuses external credentials/connections: ' + key)
    for key in ['KLING45_TG_ENABLED', 'KLING45_TG_BILLING_READY', 'KLING45_WORKER_ENABLED', 'KLING45_WORKSPACE_GENERATION_ENABLED']:
        if str(env.get(key, '0')).lower() not in {'0', '', 'false', 'no', 'off'}:
            raise RuntimeError('Paid production switches must remain off: ' + key)


class Store:
    def __init__(self, path):
        self.path = str(path)
        with closing(self.db()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS accounts(uid INTEGER PRIMARY KEY,balance INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS generations(id TEXT PRIMARY KEY,uid INTEGER NOT NULL,row TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ledger(ref TEXT PRIMARY KEY,uid INTEGER NOT NULL,amount INTEGER NOT NULL,refunded INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,job TEXT NOT NULL,phase TEXT NOT NULL,task TEXT,terminal TEXT);
                CREATE TABLE IF NOT EXISTS provider_tasks(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,scenario TEXT NOT NULL,polls INTEGER NOT NULL DEFAULT 0,payload TEXT NOT NULL);
            ''')
            db.execute('INSERT OR IGNORE INTO accounts VALUES(1001,100000)')

    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def find(self, uid, ident):
        with closing(self.db()) as db:
            row = db.execute('SELECT row FROM generations WHERE id=? AND uid=?', (ident, uid)).fetchone()
            return json.loads(row['row']) if row else None

    def reserve(self, row):
        with closing(self.db()) as db, db:
            if db.execute('SELECT count(*) FROM generations').fetchone()[0] >= 500:
                raise HTTPException(429, 'Synthetic staging capacity reached')
            db.execute('INSERT INTO generations VALUES(?,?,?)', (row['id'], int(row['user_id']), json.dumps(row)))
        return row['id']

    def balance(self, uid):
        with closing(self.db()) as db:
            row = db.execute('SELECT balance FROM accounts WHERE uid=?', (uid,)).fetchone()
            return row['balance'] if row else 0

    def charge(self, uid, tokens, *, ref_id, meta):
        with closing(self.db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM ledger WHERE ref=?', (ref_id,)).fetchone()
            if existing:
                if (existing['uid'], existing['amount']) != (uid, tokens):
                    raise ValueError('Synthetic debit conflict')
                return {'already_charged': True}
            changed = db.execute('UPDATE accounts SET balance=balance-? WHERE uid=? AND balance>=?', (tokens, uid, tokens)).rowcount
            if not changed:
                raise ValueError('Insufficient synthetic tokens')
            db.execute('INSERT INTO ledger(ref,uid,amount) VALUES(?,?,?)', (ref_id, uid, tokens))
        return {'charged': True}

    def refund(self, uid, tokens, *, ref_id, meta):
        with closing(self.db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM ledger WHERE ref=?', (ref_id,)).fetchone()
            if row is None or (row['uid'], row['amount']) != (uid, tokens):
                raise ValueError('Synthetic refund source mismatch')
            if not row['refunded']:
                db.execute('UPDATE ledger SET refunded=1 WHERE ref=?', (ref_id,))
                db.execute('UPDATE accounts SET balance=balance+? WHERE uid=?', (tokens, uid))
        return True

    def update(self, ident, patch):
        with closing(self.db()) as db, db:
            row = db.execute('SELECT row FROM generations WHERE id=?', (ident,)).fetchone()
            if row is None:
                raise ValueError('Unknown staging generation')
            data = json.loads(row['row']); data.update(patch)
            db.execute('UPDATE generations SET row=? WHERE id=?', (json.dumps(data), ident))

    def enqueue(self, job):
        with closing(self.db()) as db, db:
            db.execute('INSERT OR IGNORE INTO jobs(id,job,phase) VALUES(?,?,?)', (job['job_id'], json.dumps(job), 'queued'))

    def enqueue_proof(self, ident):
        return self.job(ident) is not None

    def job(self, ident):
        with closing(self.db()) as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            return dict(row) if row else None

    def job_state(self, ident, **updates):
        if not set(updates) <= {'phase', 'task', 'terminal'}:
            raise ValueError('Invalid staging state update')
        with closing(self.db()) as db, db:
            for key, value in updates.items():
                db.execute('UPDATE jobs SET ' + key + '=? WHERE id=?', (value, ident))

    def ports(self):
        return Ports(find=self.find, reserve=self.reserve, charge=self.charge, enqueue=self.enqueue,
                     enqueue_proof=self.enqueue_proof, refund=self.refund, update=self.update, balance=self.balance)

    def create_provider_task(self, task, ident, scenario, payload):
        with closing(self.db()) as db, db:
            db.execute('INSERT INTO provider_tasks(id,job_id,scenario,payload) VALUES(?,?,?,?)',
                       (task, ident, scenario, payload))

    def poll_provider_task(self, task):
        with closing(self.db()) as db, db:
            row = db.execute('SELECT * FROM provider_tasks WHERE id=?', (task,)).fetchone()
            if row:
                db.execute('UPDATE provider_tasks SET polls=polls+1 WHERE id=?', (task,))
                return dict(row)
        return None

    def report(self, generation):
        row = self.find(1001, generation)
        if not row:
            raise HTTPException(404, 'Unknown synthetic generation')
        with closing(self.db()) as db:
            jobs = [dict(j) for j in db.execute('SELECT id,phase,task,terminal FROM jobs WHERE json_extract(job,\'$.generation_id\')=?', (generation,))]
            refs = [json.loads(r['job'])['charge_ref_id'] for r in db.execute('SELECT job FROM jobs WHERE json_extract(job,\'$.generation_id\')=?', (generation,))]
            ledger = [dict(r) for ref in refs for r in db.execute('SELECT amount,refunded FROM ledger WHERE ref=?', (ref,))]
            creates = sum(db.execute('SELECT count(*) FROM provider_tasks WHERE job_id=?', (j['id'],)).fetchone()[0] for j in jobs)
        return {'generation': row, 'jobs': jobs, 'ledger': ledger, 'provider_creates': creates, 'synthetic_only': True}


class Worker:
    def __init__(self, store):
        self.store = store

    async def run(self, ident, scenario='success'):
        saved = self.store.job(ident)
        if not saved:
            raise HTTPException(404, 'Unknown staging job')
        if saved['terminal']:
            return {'status': saved['terminal'], 'replayed': True}
        if not saved['task'] and saved['phase'] in {'submission_inflight', 'submission_uncertain'}:
            return {'status': 'needs_reconciliation', 'created_again': False}
        job = json.loads(saved['job'])
        if saved['task']:
            job['resume_task_id'] = saved['task']
        else:
            self.store.job_state(ident, phase='submission_inflight')

        async def provider(request):
            # MockTransport handles every request; no socket, DNS, proxy or KIE call.
            if request.url.path.endswith('/createTask'):
                task = 'synthetic-' + uuid4().hex
                self.store.create_provider_task(task, ident, scenario, request.content.decode())
                if scenario == 'accepted_lost_reply':
                    return httpx.Response(502, json={'code': 502})
                return httpx.Response(200, json={'code': 200, 'data': {'taskId': task}})
            if request.url.path.endswith('/recordInfo'):
                task = request.url.params['taskId']
                row = self.store.poll_provider_task(task)
                if not row:
                    return httpx.Response(404)
                if row['scenario'] == 'pause_once' and row['polls'] == 0:
                    return httpx.Response(503)
                failed = row['scenario'] == 'failed'
                return httpx.Response(200, json={'code': 200, 'data': {'taskId': task,
                    'state': 'fail' if failed else 'success', 'failMsg': 'Synthetic failure' if failed else '',
                    'resultJson': json.dumps({'resultUrls': ['https://fixtures.example.invalid/kling45-result.mp4']})}})
            raise AssertionError('Unexpected staging provider URL')

        async def runner(**kwargs):
            return await run_kling45_task_and_wait(**kwargs, transport=httpx.MockTransport(provider), api_token='synthetic-not-a-key')

        async def persist(task):
            self.store.job_state(ident, phase='provider_running', task=task)

        async def finalize(**kwargs):
            self.store.update(kwargs['generation_id'], {'status': 'completed', 'provider_video_url': kwargs['provider_video_url'],
                                                       'download_url': '/staging/result.mp4', 'synthetic_result': True})

        try:
            ok = await process(job, on_task_id=persist, refund=self.store.refund, update=self.store.update,
                               finalize=finalize, runner=runner)
        except Kling45TaskPendingError:
            return {'status': 'pending', 'task_id': self.store.job(ident)['task']}
        terminal = 'completed' if ok else 'failed'
        self.store.job_state(ident, phase='settled', terminal=terminal)
        return {'status': terminal}


def make_app(store=None, *, verify_env=True, account_id=1001):
    if verify_env:
        validate_environment()
    if store is None:
        directory = Path(tempfile.mkdtemp(prefix='kling45-synthetic-'))
        store = Store(directory / 'state.sqlite3')
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.worker_lock = asyncio.Lock()

    @app.get('/health')
    async def health():
        return {'ok': True, 'model': 'kling45', 'synthetic_only': True, 'paid_generation_enabled': False,
                'provider_transport': 'httpx.MockTransport', 'database': 'synthetic SQLite',
                'revision': os.getenv('RENDER_GIT_COMMIT', 'local'), 'balance': store.balance(1001)}

    @app.post('/api/workspace/video/run')
    async def run(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 300000:
                raise HTTPException(413, 'Staging request too large')
        try:
            fields = json.loads(raw)
            if not isinstance(fields, dict):
                raise ValueError('Expected an object')
        except (ValueError, UnicodeError):
            raise HTTPException(400, 'Expected a JSON request object') from None
        if fields.get('provider', 'kling45') != 'kling45':
            raise HTTPException(400, 'This isolated staging accepts Kling 4.5 only')
        try:
            return await submit(fields, account_id, store.ports())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/staging/process/{job_id}')
    async def tick(job_id: str, request: Request):
        body = await request.json()
        scenario = body.get('scenario', 'success')
        if scenario not in {'success', 'pause_once', 'failed', 'accepted_lost_reply'}:
            raise HTTPException(400, 'Unknown synthetic scenario')
        async with app.state.worker_lock:
            # Recreate the worker for every call: persisted task/state owns recovery.
            return await Worker(store).run(job_id, scenario)

    @app.get('/staging/report/{generation_id}')
    async def report(generation_id: str):
        return store.report(generation_id)

    @app.get('/')
    async def index():
        return HTMLResponse('<h1>NABEX Kling 4.5 — isolated staging</h1><p>Only synthetic tokens and a mock KIE HTTP transport. Paid generations are disabled.</p><p>Workspace API: /api/workspace/video/run. Health: <a href="/health">/health</a>.</p>')

    @app.get('/staging/result.mp4')
    async def result():
        return FileResponse(Path(__file__).parent / 'tests/fixtures/kling45-staging-result.mp4',
                            media_type='video/mp4', filename='kling45-synthetic-test.mp4')
    return app


def create_app():
    return make_app()
