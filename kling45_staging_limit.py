"""Shared admission for the zero-spend Kling 4.5 staging exercise."""
import asyncio
from uuid import uuid4

from kling45_pricing import calculate_kling45_price


RESOLUTION = '480p'
DURATION = 5
MAX_TOKENS = 5


class StagingPilotLimit:
    def __init__(self, store):
        self.store = store

    async def submit(self, telegram_id, *, resolution=RESOLUTION, duration=DURATION, max_tokens=MAX_TOKENS):
        if str(telegram_id) != str(self.store.account_id):
            return 403, 'Доступ к закрытому пилоту запрещён.'
        if (type(duration) is not int or (resolution, duration) != (RESOLUTION, DURATION)
                or type(max_tokens) is not int
                or calculate_kling45_price(resolution, duration) != max_tokens
                or max_tokens > MAX_TOKENS):
            return 400, 'Для первой попытки доступны только 480p, 5 секунд и 5 токенов.'
        # Both ingress paths use this key. A process failure releases it by TTL.
        key = self.store.key('pilot-limit-active', self.store.account_id)
        attempt = uuid4().hex
        if not await asyncio.to_thread(self.store.redis.set, key, attempt, nx=True, ex=30):
            return 409, 'Уже выполняется одна задача Kling 4.5.'
        try:
            await self.simulate()
            return 200, 'Тест пройден: 480p, 5 секунд, лимит 5 токенов. Списано 0.'
        finally:
            # A late finish must not release a newer attempt's lease.
            await asyncio.to_thread(
                self.store.redis.eval,
                "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end",
                1, key, attempt,
            )

    @staticmethod
    async def simulate():
        await asyncio.sleep(2)
