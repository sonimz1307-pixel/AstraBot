"""Private access to the pre-recorded Kling fixture on Render staging."""
import asyncio
import hashlib
import logging
import re
import secrets
from pathlib import Path

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response


ORIGIN = 'https://nabex-backend-stage.onrender.com'
BOT_NAME = 'nabexstagebot'
FIXTURE = Path(__file__).parent / 'tests/fixtures/kling45-staging-result.mp4'
COOKIE = '__Host-kling45-pilot'
CAPABILITY = re.compile(r'[A-Za-z0-9_-]{43}')
LOG = logging.getLogger(__name__)


class Pilot:
    def __init__(self, store, *, origin=ORIGIN, path='/staging/pilot', bot_name=BOT_NAME,
                 staging_limit=None, happywan_path=None):
        self.store = store
        self.origin = origin
        self.path = path
        self.bot_name = bot_name
        self.staging_limit = staging_limit
        self.happywan_path = happywan_path

    def key(self, purpose, value):
        digest = hashlib.sha256(value.encode()).hexdigest()
        return self.store.key(purpose, digest)

    def grant(self, purpose, ttl):
        value = secrets.token_urlsafe(32)
        self.store.redis.set(self.key(purpose, value), str(self.store.account_id), ex=ttl)
        return value

    def allowed(self, purpose, value, *, consume=False):
        if not isinstance(value, str) or not CAPABILITY.fullmatch(value):
            return False
        read = self.store.redis.getdel if consume else self.store.redis.get
        return read(self.key(purpose, value)) == str(self.store.account_id)

    def mount(self, app):
        @app.get(self.path, response_class=HTMLResponse)
        async def page(request: Request):
            signed_in = self.allowed('pilot-session', request.cookies.get(COOKIE))
            content = (
                '<video controls playsinline preload="metadata" style="max-width:100%" '
                f'src="{self.path}/video"></video>' if signed_in else
                f'<p>Откройте <a href="https://t.me/{self.bot_name}?start=kling45">Telegram-бот NABEX</a>'
                ' и отправьте /kling45. Бот пришлёт одноразовую ссылку для входа.</p>'
            )
            if signed_in and self.staging_limit is not None:
                content += (f'<form method="post" action="{self.path}/attempt">'
                            '<button>Проверить лимит · 480p · 5 секунд</button></form>')
            if signed_in and self.happywan_path:
                content += f'<p><a href="{self.happywan_path}">Открыть HappyWan Standard</a></p>'
            return HTMLResponse(
                '<!doctype html><html lang="ru"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<title>Kling 4.5 — закрытый пилот</title><h1>Kling 4.5 — закрытый пилот</h1>'
                '<p>Тестовое видео без генерации и списаний.</p>' + content
                + f'<p id="status" role="status"></p><script src="{self.path}/login.js" defer></script></html>',
                headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
            )

        @app.get(self.path + '/login.js')
        async def login_script():
            return Response("""
const code = location.hash.slice(1);
if (code) {
    history.replaceState(null, '', location.pathname);
    fetch(location.pathname + '/session', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({code})
    }).then(response => {
        if (!response.ok) throw new Error();
        location.reload();
    }).catch(() => {
        document.querySelector('#status').textContent =
            'Ссылка недействительна или истекла. Запросите новую через /kling45.';
    });
}
""", media_type='application/javascript')

        @app.post(self.path + '/session')
        async def login(request: Request):
            if request.headers.get('origin') != self.origin:
                raise HTTPException(403, 'Access denied')
            try:
                body = await request.json()
            except ValueError:
                raise HTTPException(400, 'Invalid request') from None
            code = body.get('code') if isinstance(body, dict) else None
            if not self.allowed('pilot-login', code, consume=True):
                raise HTTPException(403, 'Access denied')
            response = Response(status_code=204, headers={'Cache-Control': 'no-store'})
            response.set_cookie(COOKIE, self.grant('pilot-session', 3600),
                                max_age=3600, secure=True, httponly=True, samesite='strict')
            return response

        @app.get(self.path + '/video')
        async def video(request: Request):
            if not self.allowed('pilot-session', request.cookies.get(COOKIE)):
                raise HTTPException(403, 'Access denied')
            return FileResponse(FIXTURE, media_type='video/mp4',
                                headers={'Cache-Control': 'private, no-store'})

        if self.staging_limit is not None:
            @app.post(self.path + '/attempt')
            async def attempt(request: Request):
                if (request.headers.get('origin') != self.origin
                        or not self.allowed('pilot-session', request.cookies.get(COOKIE))):
                    raise HTTPException(403, 'Access denied')
                status, message = await self.staging_limit.submit(self.store.account_id)
                return Response(message, status_code=status, media_type='text/plain',
                                headers={'Cache-Control': 'no-store'})

    async def command(self, call, message):
        parts = (message.get('text') or '').split()
        if not parts or message.get('chat', {}).get('type') != 'private':
            return
        command = parts[0].lower()
        happywan_command = self.happywan_path is not None and command in (
            '/happywan_confirm', f'/happywan_confirm@{self.bot_name.lower()}')
        limit_command = self.staging_limit is not None and command in (
            '/kling45_pilot', f'/kling45_pilot@{self.bot_name.lower()}')
        if not (happywan_command or limit_command or command in ('/kling45', f'/kling45@{self.bot_name.lower()}')
                or parts == ['/start', 'kling45']):
            return
        sender = message.get('from', {})
        chat = message['chat'].get('id')
        if not chat or chat != sender.get('id'):
            return
        params = {'chat_id': chat}
        if limit_command:
            _, result = await self.staging_limit.submit(chat)
            await call('sendMessage', data={**params, 'text': result})
            return
        if str(chat) != str(self.store.account_id):
            model = 'HappyWan' if happywan_command else 'Kling 4.5'
            await call('sendMessage', data={**params, 'text': f'Доступ к закрытому пилоту {model} запрещён.'})
            return
        code = self.grant('pilot-login', 300)
        if happywan_command:
            await call('sendMessage', data={**params, 'text': 'Тест HappyWan. Одноразовый вход, 5 минут:\n'
                                           + self.origin + self.path + '#' + code,
                                           'disable_web_page_preview': 'true'})
            return
        with FIXTURE.open('rb') as video:
            await call('sendVideo', data={**params, 'caption': 'Kling 4.5 · тестовый MP4. Без списаний.'},
                       files={'video': ('kling45-test.mp4', video, 'video/mp4')})
        await call('sendMessage', data={**params, 'text': 'Одноразовый вход, 5 минут:\n'
                                       + self.origin + self.path + '#' + code,
                                       'disable_web_page_preview': 'true'})

    async def poll(self, token):
        async with httpx.AsyncClient(base_url=f'https://api.telegram.org/bot{token}/',
                                     timeout=35, trust_env=False) as client:
            async def call(method, **kwargs):
                response = await client.post(method, **kwargs)
                response.raise_for_status()
                payload = response.json()
                if not payload.get('ok'):
                    raise RuntimeError('Telegram operation failed')
                return payload['result']

            verified = False
            while True:
                try:
                    if not verified:
                        bot = await call('getMe')
                        if bot.get('username', '').lower() != BOT_NAME:
                            LOG.error('Kling staging Telegram disabled: token is not NabexStageBot')
                            return
                        webhook = await call('getWebhookInfo')
                        if webhook.get('url'):
                            LOG.error('Kling staging Telegram disabled: bot already has a webhook')
                            return
                        verified = True
                        LOG.info('Kling staging Telegram verified NabexStageBot')
                    lock = self.store.redis.lock(self.store.key('pilot-telegram', 'poll-lock'), timeout=120)
                    if lock.acquire(blocking=False):
                        try:
                            key = self.store.key('pilot-telegram', 'offset')
                            offset = int(self.store.redis.get(key) or 0)
                            updates = await call('getUpdates', json={'offset': offset, 'timeout': 15,
                                                                     'limit': 1, 'allowed_updates': ['message']})
                            for update in updates:
                                # Acknowledge once before delivery to avoid duplicate videos on ambiguous network errors.
                                self.store.redis.set(key, update['update_id'] + 1)
                                await self.command(call, update.get('message') or {})
                        finally:
                            lock.release()
                except Exception as exc:
                    LOG.warning('Kling staging Telegram request failed (%s)', type(exc).__name__)
                    await asyncio.sleep(4)
                await asyncio.sleep(1)
