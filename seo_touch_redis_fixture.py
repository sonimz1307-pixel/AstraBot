"""Synthetic-only Redis first-touch prototype for issue #47.

Never imported by runtime handlers. Explicit test client and fixture-only
subjects; no environment credentials, production Redis factory or live IDs.
"""
import asyncio
import hashlib
import hmac
import re
from dataclasses import dataclass

from telegram_seo_attribution import SEO_SOURCES

PREFIX = "nabex:seo:fixture:v1:"
RETENTION_SECONDS = 60 * 86400
MAX_EVENT_AGE = 7 * 86400
SOURCES = tuple(sorted(SEO_SOURCES))
MASK_MAX = (1 << len(SOURCES)) - 1
TIMEOUT = 1.0

# Redis 7; server time bounds absolute expiration, never refresh on duplicates.
# A single key per synthetic subject stores earliest timestamp and source mask.
RECORD = """
local clock = redis.call('TIME')
local now = tonumber(clock[1])
local nowms = now*1000 + math.floor(tonumber(clock[2])/1000)
local at = tonumber(ARGV[1])
local mask = tonumber(ARGV[2])
local retention = tonumber(ARGV[3])
local maxage = tonumber(ARGV[4])
local maxmask = tonumber(ARGV[5])
if at > now or at < now-maxage then return -1 end
local deadline = (at+retention)*1000
local existing = redis.call('GET', KEYS[1])
if not existing then
  redis.call('SET', KEYS[1], ARGV[1] .. ':' .. ARGV[2], 'PXAT', deadline)
  return 1
end
local oldat, oldmask = string.match(existing, '^(%d+):(%d+)$')
oldat, oldmask = tonumber(oldat), tonumber(oldmask)
local expiry = redis.call('PEXPIRETIME', KEYS[1])
if not oldat or not oldmask or oldmask < 1 or oldmask > maxmask
  or oldat > now or expiry <= nowms or expiry > (oldat+retention)*1000 then
  return redis.error_reply('invalid fixture touch state')
end
if at > oldat then return 0 end
if at == oldat then
  mask = bit.bor(oldmask, mask)
  if mask == oldmask then return 0 end
end
deadline = math.min(deadline, expiry)
redis.call('SET', KEYS[1], ARGV[1] .. ':' .. tostring(mask), 'PXAT', deadline)
return 1
"""


@dataclass(frozen=True)
class Touch:
    at: int
    sources: tuple

    @property
    def source(self):
        return self.sources[0] if len(self.sources) == 1 else None


class FixtureTouchStore:
    """Caller owns an isolated Redis client and a synthetic test secret."""

    def __init__(self, redis, *, secret, run_id):
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("fixture secret must be at least 32 bytes")
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9-]{1,48}", run_id):
            raise ValueError("invalid fixture run namespace")
        self.redis = redis
        self.secret = secret
        self.prefix = PREFIX + run_id + ":"

    def _key(self, subject):
        if not isinstance(subject, str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,64}", subject):
            raise ValueError("synthetic subjects only")
        digest = hmac.new(self.secret, ("seo-fixture-v1:telegram:" + subject).encode("ascii"),
                          hashlib.sha256).hexdigest()
        return self.prefix + digest

    async def record(self, subject, source, at):
        key = self._key(subject)
        if source not in SOURCES:
            raise ValueError("unknown source")
        if type(at) is not int or not 0 < at < 2**40:
            raise ValueError("integer UTC epoch seconds required")
        result = await asyncio.wait_for(self.redis.eval(
            RECORD, 1, key, at, 1 << SOURCES.index(source),
            RETENTION_SECONDS, MAX_EVENT_AGE, MASK_MAX,
        ), TIMEOUT)
        if result == -1:
            return "outside_window"
        if result == 0:
            return "unchanged"
        if result == 1:
            return "recorded"
        raise ValueError("unexpected fixture Redis response")

    async def read(self, subject):
        key = self._key(subject)
        # Read value and expiration from the same transactional snapshot.
        pipe = self.redis.pipeline(transaction=True)
        pipe.get(key)
        pipe.pexpiretime(key)
        value, expiry = await asyncio.wait_for(pipe.execute(), TIMEOUT)
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("ascii")
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]+:[0-9]+", value):
            raise ValueError("invalid fixture touch")
        at, mask = map(int, value.split(":"))
        if not 0 < at < 2**40 or not 0 < mask <= MASK_MAX or not at*1000 < expiry <= (at + RETENTION_SECONDS)*1000:
            raise ValueError("invalid fixture expiration or mask")
        return Touch(at, tuple(s for i, s in enumerate(SOURCES) if mask & (1 << i)))

    async def erase(self, subject):
        """Fixture deletion only; live erasure/replay policy not implemented."""
        return bool(await asyncio.wait_for(self.redis.delete(self._key(subject)), TIMEOUT))
