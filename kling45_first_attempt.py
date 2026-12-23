"""Single-use admission for the first billable attempt, shared by both channels."""
import os

from kling45_pilot_access import kling45_pilot_allowed
from kling45_pricing import calculate_kling45_price


RESOLUTION = '480p'
DURATION = 5
MAX_TOKENS = 5
DAILY_WINDOW_SECONDS = 24 * 60 * 60


class FirstAttemptRejected(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def kling45_public_enabled():
    return os.getenv('KLING45_PUBLIC_ENABLED') == '1'


def kling45_1080p_enabled():
    return kling45_public_enabled() and os.getenv('KLING45_1080P_ENABLED') == '1'


def kling45_generation_allowed(telegram_id):
    return kling45_public_enabled() or kling45_pilot_allowed(telegram_id)


async def reserve_generation(redis, telegram_id, account_id, request_id, *, duration, resolution, max_tokens):
    if not kling45_public_enabled():
        return await reserve_first_attempt(redis, telegram_id, request_id, duration=duration,
                                           resolution=resolution, max_tokens=max_tokens)
    _validate_quote(duration, resolution, max_tokens, allow_1080p=kling45_1080p_enabled())
    if type(account_id) is not int or account_id <= 0:
        raise FirstAttemptRejected(403, 'Войдите в аккаунт NABEX.')
    key = f'nabex:kling45:daily:v1:{account_id}'
    if not await redis.set(key, request_id, nx=True, ex=DAILY_WINDOW_SECONDS):
        raise FirstAttemptRejected(409, 'Для Kling 4.5 доступна одна генерация за 24 часа на сайте и в Telegram.')


async def reserve_first_attempt(redis, telegram_id, request_id, *, duration, resolution, max_tokens,
                                namespace='nabex:kling45:first-billable-pilot:v1'):
    if not kling45_pilot_allowed(telegram_id):
        raise FirstAttemptRejected(403, 'Kling 4.5 доступен только владельцу пилота.')
    _validate_quote(duration, resolution, max_tokens)
    # Keep the pilot reservation through success, failure and ambiguous outcomes.
    key = f'{namespace}:{int(telegram_id)}'
    if not await redis.set(key, request_id, nx=True):
        raise FirstAttemptRejected(409, 'Первая попытка Kling 4.5 уже зарезервирована.')


def _validate_quote(duration, resolution, max_tokens, *, allow_1080p=False):
    expected = 20 if allow_1080p and resolution == '1080p' else MAX_TOKENS
    allowed = {RESOLUTION, '1080p'} if allow_1080p else {RESOLUTION}
    if (type(duration) is not int or (duration != DURATION or resolution not in allowed)
            or type(max_tokens) is not int or max_tokens != expected
            or calculate_kling45_price(resolution, duration) != expected):
        message = (
            'Kling 4.5: 5 секунд, 480p за 5 токенов или 1080p за 20 токенов.'
            if allow_1080p else 'Kling 4.5: 480p, 5 секунд, 5 токенов.'
        )
        raise FirstAttemptRejected(400, message)
