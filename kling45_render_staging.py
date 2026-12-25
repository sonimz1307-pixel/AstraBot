"""Synthetic-only entry point for the existing Render acceptance service."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from uuid import uuid4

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


def create_app():
    if os.environ.get('KLING45_RENDER_SYNTHETIC') != '1':
        raise RuntimeError('Explicit synthetic Render mode required')
    app = FastAPI()

    @app.get('/health')
    def health():
        return {'ok': True, 'mode': 'synthetic', 'revision': os.getenv('RENDER_GIT_COMMIT')}

    @app.post('/staging/voice-studio/failure')
    async def voice_failure(paid: bool = False):
        remaining = 5
        paid_balance = 20
        account = {'remaining': remaining, 'paid_balance': paid_balance}
        jobs = []
        states = []
        voice = 'pNInz6obpgDQGcFmaJgB'
        model = 'eleven_turbo_v2_5'

        def consume(user_id, text):
            if paid:
                return None
            account['remaining'] -= 1
            return {'remaining': account['remaining']}

        def release(user_id, feature):
            account['remaining'] += 1

        async def enqueue(job, *, queue_name):
            jobs.append(job)

        class Payload(SimpleNamespace):
            def model_dump(self):
                return vars(self)

        common = {'Dict': Dict, 'Any': Any, 'FEATURE_TTS': 'tts', 'release_free_usage': release}
        api = _load_function('app/routers/web_workspace_api.py', 'workspace_tts_run', {
            **common, 'TTSGenerateIn': Payload, 'Depends': lambda dependency: None,
            'get_current_workspace_user': lambda: None, 'HTTPException': HTTPException,
            'ALLOWED_VOICE_IDS': {voice}, 'ALLOWED_VOICES': [{'voice_id': voice, 'name': 'Adam'}],
            '_WORKSPACE_TTS_ALLOWED_MODELS': {model}, '_WORKSPACE_TTS_ALLOWED_FORMATS': {'mp3_44100_128'},
            '_workspace_consume_free_tts': consume, '_utc_now_iso': lambda: 'synthetic',
            '_insert_workspace_voice_generation': lambda row: 'voice-fixture',
            'enqueue_job': enqueue, 'uuid4': uuid4, 'WORKSPACE_MEDIA_QUEUE_NAME': 'memory',
        })
        worker = _load_function('app/services/workspace_worker_jobs.py', 'process_workspace_tts_job', {
            **common, 'ww': SimpleNamespace(
                TTSGenerateIn=Payload, _utc_now_iso=lambda: 'synthetic',
                _update_workspace_voice_generation=lambda generation, row: states.append(row),
                _workspace_tts_language_code=lambda value: value,
                _workspace_tts_voice_settings=lambda payload: {},
                _get_tts=KieFailure,
                _mark_workspace_voice_generation_failed=lambda generation, error, **kw: states.append(
                    {'status': 'failed', 'error': error, **kw}
                ),
            ),
        })
        before = dict(account)
        queued = await api(Payload(voice_id=voice, model_id=model, output_format='mp3_44100_128',
                                   text='synthetic fixture', language_code=None), {'telegram_user_id': 1})
        after_request = dict(account)
        await worker(jobs.pop())
        return {'queued': queued['status'], 'result': states[-1], 'before': before,
                'after_request': after_request, 'after_error': account}

    return app
