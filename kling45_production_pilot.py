"""Opt-in delivery of the fixed Kling 4.5 demo from the working bot."""
import os
from functools import lru_cache

import httpx
from redis import Redis

from kling45_pilot_access import kling45_pilot_account_id
from kling45_staging_pilot import Pilot


PATH = '/api/workspace/kling45-pilot'


class ProductionPilotStore:
    def __init__(self, account_id):
        self.account_id = account_id
        self.redis = Redis.from_url(os.environ['REDIS_URL'], decode_responses=True,
                                    socket_connect_timeout=3, socket_timeout=3)

    @staticmethod
    def key(group, ident):
        return f'nabex:kling45:production-fixture:{group}:{ident}'


@lru_cache(maxsize=1)
def production_pilot():
    if os.getenv('KLING45_PRODUCTION_FIXTURE_ENABLED') != '1':
        return None
    owner = kling45_pilot_account_id()
    if owner is None:
        raise RuntimeError('Kling 4.5 fixture delivery requires one configured account')
    return Pilot(ProductionPilotStore(owner), origin='https://nabex.ru',
                 path=PATH, bot_name='NeiroAstraBot')


async def deliver_production_fixture(pilot, message, telegram_api_base):
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        async def send(method, **kwargs):
            try:
                reply = await client.post(f'{telegram_api_base}/{method}', **kwargs)
                ok = reply.is_success and reply.json().get('ok')
            except (httpx.HTTPError, ValueError):
                ok = False
            if not ok:
                raise RuntimeError('Kling 4.5 test delivery failed')

        await pilot.command(send, message)
