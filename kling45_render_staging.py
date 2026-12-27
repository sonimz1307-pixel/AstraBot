"""Synthetic-only entry point for the existing Render acceptance service."""
import ast
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from uuid import uuid4
from urllib.parse import urlsplit

from redis import Redis

from fastapi import FastAPI, HTTPException


def _load_function(file, name, namespace):
    path = Path(__file__).parent / file
    tree = ast.parse(path.read_bytes(), filename=str(path))
    function = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    function.decorator_list = []
    # The acceptance app runs the actual handlers with isolated dependencies.
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


class KieFailure:
    async def tts(self, **kwargs):
        raise RuntimeError('400 Invalid voice_id')


QUEUE = 'nabex:voice:synthetic:v1:jobs'


def _store():
    url = os.environ['REDIS_URL']
    if os.environ.get('KLING45_RENDER_SYNTHETIC') != '1' or urlsplit(url).hostname != 'red-d8mcur3bc2fs73dr2d4g':
        raise RuntimeError('Isolated staging Redis required')
    return Redis.from_url(url, decode_responses=True, socket_timeout=8)


def _common(store, key):
    def release(user_id, feature):
        store.hincrby(key, 'remaining', 1)
    return {'Dict': Dict, 'Any': Any, 'FEATURE_TTS': 'tts', 'release_free_usage': release}


class Payload(SimpleNamespace):
    def model_dump(self):
        return vars(self)


async def _process(store, item):
    key = item['key']
    worker = _load_function('app/services/workspace_worker_jobs.py', 'process_workspace_tts_job', {
        **_common(store, key), 'ww': SimpleNamespace(
            TTSGenerateIn=Payload, _utc_now_iso=lambda: 'synthetic',
            _update_workspace_voice_generation=lambda generation, row: store.hset(key, 'status', row['status']),
            _workspace_tts_language_code=lambda value: value, _workspace_tts_voice_settings=lambda payload: {},
            _get_tts=KieFailure,
            _mark_workspace_voice_generation_failed=lambda generation, error, **kw: store.hset(
                key, mapping={'status': 'failed', 'error': error, 'error_code': kw['error_code'],
                              'worker_revision': os.environ['RENDER_GIT_COMMIT']}
            ),
        ),
    })
    if store.exists(key):
        await worker(item['job'])


def create_app():
    store = _store()
    store.ping()
    app = FastAPI()

    @app.get('/health')
    def health():
        return {'ok': True, 'mode': 'synthetic', 'revision': os.getenv('RENDER_GIT_COMMIT')}

    @app.post('/staging/voice-studio/failure')
    async def voice_failure(paid: bool = False):
        key = f'nabex:voice:synthetic:v1:fixture:{uuid4().hex}'
        with store.pipeline() as pipe:
            pipe.hset(key, mapping={'remaining': 5, 'paid_balance': 20, 'status': 'queued'})
            pipe.expire(key, 120)
            pipe.execute()
        voice = 'pNInz6obpgDQGcFmaJgB'
        model = 'eleven_turbo_v2_5'
        jobs = []

        def balances():
            return {field: int(value) for field, value in zip(
                ('remaining', 'paid_balance'), store.hmget(key, 'remaining', 'paid_balance')
            )}

        def consume(user_id, text):
            if paid:
                return None
            return {'remaining': store.hincrby(key, 'remaining', -1)}

        async def enqueue(job, *, queue_name):
            jobs.append(job)

        api = _load_function('app/routers/web_workspace_api.py', 'workspace_tts_run', {
            **_common(store, key), 'TTSGenerateIn': Payload, 'Depends': lambda dependency: None,
            'get_current_workspace_user': lambda: None, 'HTTPException': HTTPException,
            'ALLOWED_VOICE_IDS': {voice}, 'ALLOWED_VOICES': [{'voice_id': voice, 'name': 'Adam'}],
            '_WORKSPACE_TTS_ALLOWED_MODELS': {model}, '_WORKSPACE_TTS_ALLOWED_FORMATS': {'mp3_44100_128'},
            '_workspace_consume_free_tts': consume, '_utc_now_iso': lambda: 'synthetic',
            '_insert_workspace_voice_generation': lambda row: 'voice-fixture',
            'enqueue_job': enqueue, 'uuid4': uuid4, 'WORKSPACE_MEDIA_QUEUE_NAME': 'synthetic',
        })
        before = balances()
        queued = await api(Payload(voice_id=voice, model_id=model, output_format='mp3_44100_128',
                                   text='synthetic fixture', language_code=None), {'telegram_user_id': 1})
        after_request = balances()
        store.rpush(QUEUE, json.dumps({'key': key, 'job': jobs.pop()}))
        for _ in range(40):
            row = store.hgetall(key)
            if row.get('status') == 'failed':
                return {'queued': queued['status'], 'result': row, 'before': before,
                        'after_request': after_request, 'after_error': balances()}
            await asyncio.sleep(0.25)
        raise HTTPException(504, 'Synthetic worker did not finish')

    from staging_trends_telegram import register

    register(app)
    from isolated_telegram_preview import register as register_workshop_preview
    register_workshop_preview(
        app, fixtures=Path(__file__).parent / "workshop_preview_fixtures",
    )
    from workshop_staging_editor import router as workshop_editor
    app.include_router(workshop_editor)
    from toapis_video_staging_ui import video_studio_router
    app.include_router(video_studio_router(store))
    return app


async def _run_worker():
    store = _store()
    while True:
        entry = store.blpop(QUEUE, timeout=5)
        if entry:
            await _process(store, json.loads(entry[1]))


if __name__ == '__main__':
    asyncio.run(_run_worker())
