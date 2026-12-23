"""Single-use admission for the first billable attempt, shared by both channels."""
from kling45_pilot_access import kling45_pilot_allowed
from kling45_pricing import calculate_kling45_price


RESOLUTION = '480p'
DURATION = 5
MAX_TOKENS = 5


class FirstAttemptRejected(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


async def reserve_first_attempt(redis, telegram_id, request_id, *, duration, resolution, max_tokens,
                                namespace='nabex:kling45:first-billable-pilot:v1'):
    if not kling45_pilot_allowed(telegram_id):
        raise FirstAttemptRejected(403, 'Kling 4.5 доступен только владельцу пилота.')
    if (type(duration) is not int or (duration, resolution) != (DURATION, RESOLUTION)
            or type(max_tokens) is not int or max_tokens != MAX_TOKENS
            or calculate_kling45_price(resolution, duration) != MAX_TOKENS):
        raise FirstAttemptRejected(400, 'Первая попытка Kling 4.5: 480p, 5 секунд, максимум 5 токенов.')
    # Keep the reservation through success, failure and ambiguous outcomes.
    # This pilot authorizes one paid attempt total; Redis restarts must not
    # expire the reservation while the provider task may still be running.
    key = f'{namespace}:{int(telegram_id)}'
    if not await redis.set(key, request_id, nx=True):
        raise FirstAttemptRejected(409, 'Первая попытка Kling 4.5 уже зарезервирована.')
