"""Dedicated Render entry points for the synthetic Kling 4.5 acceptance run."""
import asyncio
import hmac
import json
import os
import sys
from contextlib import suppress
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from redis import Redis
from starlette.routing import Match

from kling45_pilot_access import kling45_pilot_account_id
from kling45_pricing import KLING45_TOKENS_PER_SEC, calculate_kling45_price
from kling45_staging import Worker, make_app
from kling45_staging_limit import StagingPilotLimit
from kling45_staging_pilot import Pilot
from kling45_workspace import Ports


SUPABASE_URL = 'https://hdvxbqublximmgbmmybl.supabase.co'
REDIS_HOST = 'red-d8mcur3bc2fs73dr2d4g'
SCENARIOS = {'success', 'pause_once', 'failed', 'accepted_lost_reply'}


class RenderStore:
    def __init__(self):
        if os.environ.get('KLING45_RENDER_SYNTHETIC') != '1':
            raise RuntimeError('Explicit synthetic Render mode required')
        self.account_id = kling45_pilot_account_id()
        if self.account_id is None:
            raise RuntimeError('A single verified pilot Telegram account is required')
        if os.environ['SUPABASE_URL'].rstrip('/') != SUPABASE_URL:
            raise RuntimeError('Unexpected Supabase project')
        redis_url = os.environ['REDIS_URL']
        if urlsplit(redis_url).hostname != REDIS_HOST:
            raise RuntimeError('Unexpected Redis instance')
        run = UUID(os.environ['KLING45_STAGING_RUN_ID'])
        self.run_id = str(run)
        self.prefix = f'nabex:kling45:synthetic:{run}:'
        self.queue = self.key('queue', 'worker')
        self.redis = Redis.from_url(redis_url, decode_responses=True, socket_timeout=8)
        self.redis.ping()
        credential = os.environ['KLING45_STAGING_SUPABASE_SERVICE_KEY']
        self.db = httpx.Client(base_url=SUPABASE_URL + '/rest/v1/', timeout=8,
                               headers={'apikey': credential, 'Authorization': f'Bearer {credential}'},
                               trust_env=False)
        self.balance(self.account_id)

    def key(self, group, ident):
        return f'{self.prefix}{group}:{ident}'

    def get(self, group, ident):
        value = self.redis.get(self.key(group, ident))
        return json.loads(value) if value else None

    def put(self, group, ident, value, *, nx=False):
        return self.redis.set(self.key(group, ident), json.dumps(value), nx=nx, ex=86400)

    def rpc(self, action, ref, amount):
        response = self.db.post(f'rpc/kling45_staging_{action}',
                                json={'p_run': self.run_id, 'p_ref': ref, 'p_amount': amount})
        response.raise_for_status()
        return response.json()

    def charge(self, uid, tokens, *, ref_id, meta):
        return self.rpc('debit', ref_id, tokens)

    def refund(self, uid, tokens, *, ref_id, meta):
        return self.rpc('refund', ref_id, tokens)

    def balance(self, uid):
        response = self.db.get('kling45_staging_wallet',
                               params={'run_id': f'eq.{self.run_id}', 'select': 'balance'})
        response.raise_for_status()
        rows = response.json()
        return rows[0]['balance'] if rows else 100000

    def find(self, uid, ident):
        row = self.get('gen', ident)
        return row if row and row['user_id'] == str(uid) else None

    def reserve(self, row):
        if not self.put('gen', row['id'], row, nx=True):
            raise ValueError('Synthetic generation already exists')

    def update(self, ident, patch):
        row = self.get('gen', ident)
        row.update(patch)
        self.put('gen', ident, row)

    def enqueue(self, job):
        ident = job['job_id']
        with self.redis.pipeline() as pipe:
            pipe.set(self.key('job', ident), json.dumps({'id': ident, 'phase': 'queued',
                     'task': None, 'terminal': None, 'job': json.dumps(job)}), ex=86400, nx=True)
            pipe.set(self.key('job_for', job['generation_id']), json.dumps(ident), ex=86400)
            pipe.execute()

    def enqueue_proof(self, ident):
        return self.job(ident) is not None

    def job(self, ident):
        return self.get('job', ident)

    def job_state(self, ident, **updates):
        job = self.job(ident)
        job.update(updates)
        self.put('job', ident, job)

    def create_provider_task(self, task, ident, scenario, payload):
        # The worker lock serializes provider requests for each job.
        with self.redis.pipeline() as pipe:
            pipe.set(self.key('task', task), json.dumps({'scenario': scenario, 'polls': 0}), ex=86400)
            pipe.incr(self.key('creates', ident))
            pipe.expire(self.key('creates', ident), 86400)
            pipe.execute()

    def poll_provider_task(self, task):
        row = self.get('task', task)
        if row:
            self.put('task', task, {**row, 'polls': row['polls'] + 1})
        return row

    def ports(self):
        return Ports(find=self.find, reserve=self.reserve, charge=self.charge, refund=self.refund,
                     update=self.update, balance=self.balance, enqueue=self.enqueue,
                     enqueue_proof=self.enqueue_proof)

    def report(self, ident):
        row = self.find(self.account_id, ident)
        if not row:
            raise HTTPException(404, 'Unknown synthetic generation')
        job_id = self.get('job_for', ident)
        saved = self.job(job_id) if job_id else None
        if not saved:
            return {'generation': row, 'jobs': [], 'ledger': [], 'provider_creates': 0}
        response = self.db.get('kling45_staging_ledger', params={
            'run_id': f'eq.{self.run_id}', 'ref_id': 'eq.' + json.loads(saved['job'])['charge_ref_id'],
            'select': 'amount,refunded'})
        response.raise_for_status()
        return {'generation': row, 'jobs': [{k: saved[k] for k in ('id', 'phase', 'task', 'terminal')}],
                'ledger': response.json(), 'provider_creates': int(self.redis.get(self.key('creates', job_id)) or 0),
                'synthetic_only': True}


def create_app():
    secret = os.environ['KLING45_STAGING_ACCESS_TOKEN']
    if len(secret) < 32:
        raise RuntimeError('A dedicated acceptance token is required')
    store = RenderStore()
    app = make_app(store, verify_env=False, account_id=store.account_id)
    app.router.routes[:] = [r for r in app.router.routes if r.path not in ('/health', '/staging/process/{job_id}')]
    happywan_enabled = os.environ.get('HAPPYWAN_CONFIRMATION_STAGING') == '1'
    pilot = Pilot(store, staging_limit=StagingPilotLimit(store),
                  happywan_path='/staging/happywan' if happywan_enabled else None)
    pilot.mount(app)
    happywan_routes = ()
    if happywan_enabled:
        from happywan_confirmation_staging import routes as mount_happywan
        from kling45_staging_pilot import COOKIE

        if str(store.account_id) != os.environ.get('KLING45_PILOT_TELEGRAM_ID'):
            raise RuntimeError('HappyWan and the staging bot must use the same pilot account')

        def authenticate_happywan(request):
            if pilot.allowed('pilot-session', request.cookies.get(COOKIE)):
                return {'telegram_user_id': store.account_id}
            return None

        first_route = len(app.router.routes)
        mount_happywan(app, authenticate_happywan)
        happywan_routes = tuple(app.router.routes[first_route:])

    @app.on_event('startup')
    async def start_telegram():
        token = os.environ.get('KLING45_STAGE_BOT_TOKEN') or os.environ.get('TELEGRAM_BOT_TOKEN')
        app.state.pilot_telegram = asyncio.create_task(pilot.poll(token)) if token else None

    @app.on_event('shutdown')
    async def stop_telegram():
        task = app.state.pilot_telegram
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    @app.middleware('http')
    async def require_token(request, call_next):
        read_only_preview = request.method == 'GET' and request.url.path in ('/health', '/staging/quote')
        pilot_routes = {
            ('GET', '/staging/pilot'), ('GET', '/staging/pilot/login.js'),
            ('POST', '/staging/pilot/session'), ('GET', '/staging/pilot/video'),
            ('POST', '/staging/pilot/attempt'),
        }
        happywan_request = any(route.matches(request.scope)[0] == Match.FULL for route in happywan_routes)
        if not (read_only_preview or happywan_request or (request.method, request.url.path) in pilot_routes) and not hmac.compare_digest(
                request.headers.get('authorization', '').encode(), f'Bearer {secret}'.encode()):
            return JSONResponse({'detail': 'Acceptance token required'}, status_code=401)
        return await call_next(request)

    @app.get('/health')
    async def health():
        return {'ok': True, 'synthetic_only': True, 'paid_generation_enabled': False,
                'provider_transport': 'httpx.MockTransport', 'database': 'nabex-trends-staging',
                'redis': 'nabex-redis-stage', 'revision': os.environ.get('RENDER_GIT_COMMIT', 'local'),
                'worker_ready': bool(store.redis.exists(store.key('worker', 'heartbeat')))}

    @app.get('/staging/quote', response_class=HTMLResponse)
    async def quote_preview(resolution: str = '1080p', duration: int = 5):
        if resolution not in KLING45_TOKENS_PER_SEC:
            raise HTTPException(400, 'Unsupported resolution')
        try:
            tokens = calculate_kling45_price(resolution, duration)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        sizes = ''.join(f'<option{" selected" if size == resolution else ""}>{size}</option>'
                        for size in KLING45_TOKENS_PER_SEC)
        rates = ', '.join(f'{size} — {rate} ток./с' for size, rate in KLING45_TOKENS_PER_SEC.items())
        return f'''<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kling 4.5 Preview — NABEX staging</title>
<style>body{{font:1rem system-ui;max-width:36rem;margin:3rem auto;padding:0 1rem}}
form{{display:grid;gap:.8rem}} label{{display:grid;gap:.25rem}} input,select,button{{font:inherit;padding:.45rem}}</style>
<h1>Kling 4.5 Preview</h1><p>{rates}</p>
<form method="get">
<label>Разрешение<select name="resolution">{sizes}</select></label>
<label>Длительность, сек.<input name="duration" type="number" min="3" max="45" required value="{duration}"></label>
<button type="submit">Рассчитать цену</button></form>
<p>Итого <strong>{tokens} ток.</strong> за {duration} сек. в {resolution}</p>
<button disabled>Генерация отключена</button>
<p><a href="/staging/pilot">Войти в закрытый пилот</a></p></html>'''

    @app.post('/staging/process/{job_id}')
    async def dispatch(job_id: UUID, request: Request):
        ident = str(job_id)
        body = await request.json()
        scenario = body.get('scenario', 'success') if isinstance(body, dict) else None
        if scenario not in SCENARIOS:
            raise HTTPException(400, 'Unknown scenario')
        if not store.job(ident):
            raise HTTPException(404, 'Unknown job')
        if not store.redis.exists(store.key('worker', 'heartbeat')):
            raise HTTPException(503, 'Synthetic worker unavailable')
        ticket = uuid4().hex
        with store.redis.pipeline() as pipe:
            pipe.lpush(store.queue, json.dumps({'ticket': ticket, 'job': ident, 'scenario': scenario}))
            pipe.expire(store.queue, 86400)
            pipe.execute()
        for _ in range(100):
            result = store.get('result', ticket)
            if result:
                if result.get('status') == 'worker_error':
                    raise HTTPException(502, 'Synthetic worker failed')
                return result
            await asyncio.sleep(0.2)
        raise HTTPException(504, 'Synthetic worker did not answer')

    return app


async def run_kling_worker(store):
    while True:
        store.redis.set(store.key('worker', 'heartbeat'), '1', ex=30)
        item = await asyncio.to_thread(store.redis.brpop, store.queue, timeout=4)
        if not item:
            continue
        task = json.loads(item[1])
        try:
            with store.redis.lock(store.key('lock', task['job']), timeout=90, blocking_timeout=10):
                result = await asyncio.wait_for(Worker(store).run(task['job'], task['scenario']), timeout=18)
        except Exception as exc:
            print(f'Synthetic worker error: {type(exc).__name__}', file=sys.stderr, flush=True)
            result = {'status': 'worker_error'}
        store.put('result', task['ticket'], result)


async def worker():
    store = RenderStore()
    if os.environ.get('HAPPYWAN_CONFIRMATION_STAGING') != '1':
        await run_kling_worker(store)
        return

    from happywan_confirmation_staging import consume_confirmed, require_staging

    require_staging()
    async with asyncio.TaskGroup() as workers:
        workers.create_task(run_kling_worker(store))
        workers.create_task(consume_confirmed())


if __name__ == '__main__':
    asyncio.run(worker())
