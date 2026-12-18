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
MAX_FIXTURE_ADMISSIONS = 10000

# Optional run-level guard: a non-sliding admission budget, not a live quota.
# Each admission reserves up to two keys (touch + erasure marker). Slots
# are deliberately never recycled, even on expiry or failed writes.
GUARD = """
local function guard_state()
  if #KEYS == 2 then return nil end
  local v = redis.call('HMGET', KEYS[3], 'cap', 'admitted', 'enabled')
  local cap, used = tonumber(v[1]), tonumber(v[2])
  if not cap or not used or cap < 1 or cap > 10000 or used < 0
    or cap ~= math.floor(cap) or used ~= math.floor(used) or used > cap
    or (v[3] ~= '0' and v[3] ~= '1') then
    error('invalid or missing fixture guard')
  end
  return {cap, used, v[3]}
end
local function reserve(g)
  if not g or redis.call('EXISTS', KEYS[1], KEYS[2]) > 0 then return true end
  if g[2] >= g[1] then return false end
  redis.call('HINCRBY', KEYS[3], 'admitted', 1)
  return true
end
"""

# Redis 7; server time bounds absolute expiration, never refresh on duplicates.
# A single key per synthetic subject stores earliest timestamp and source mask.
RECORD = GUARD + """
local g = guard_state()
if g and g[3] ~= '1' then return -3 end
local clock = redis.call('TIME')
local now = tonumber(clock[1])
local nowms = now*1000 + math.floor(tonumber(clock[2])/1000)
local at = tonumber(ARGV[1])
local mask = tonumber(ARGV[2])
local retention = tonumber(ARGV[3])
local maxage = tonumber(ARGV[4])
local maxmask = tonumber(ARGV[5])
if at > now or at < now-maxage then return -1 end
local erased = redis.call('GET', KEYS[2])
if erased then
  local cutoff = tonumber(erased)
  local expiry = redis.call('PEXPIRETIME', KEYS[2])
  if not cutoff or cutoff ~= math.floor(cutoff) or cutoff > now
    or expiry <= nowms or expiry > (cutoff+maxage+1)*1000 then
    return redis.error_reply('invalid fixture erasure state')
  end
  if at <= cutoff then return -2 end
end
local deadline = (at+retention)*1000
local existing = redis.call('GET', KEYS[1])
if not existing then
  if not reserve(g) then return -4 end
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


# Bounded synthetic replay guard. The original source is deleted atomically.
# Retain only the cutoff for the maximum accepted event age plus one second.
# This is not a permanent opt-out or a live erasure policy.
ERASE = GUARD + """
local g = guard_state()
local now = tonumber(redis.call('TIME')[1])
local maxage = tonumber(ARGV[1])
local existed = redis.call('EXISTS', KEYS[1])
local prior = redis.call('GET', KEYS[2])
if existed == 0 and prior then
  local cutoff = tonumber(prior)
  if not cutoff or cutoff ~= math.floor(cutoff) or cutoff > now
    or redis.call('PEXPIRETIME', KEYS[2]) <= 0
    or redis.call('PEXPIRETIME', KEYS[2]) > (cutoff+maxage+1)*1000 then
    return redis.error_reply('invalid fixture erasure state')
  end
  return 0
end
if not reserve(g) then return 0 end
redis.call('SET', KEYS[2], tostring(now), 'PXAT', (now+maxage+1)*1000)
redis.call('DEL', KEYS[1])
return existed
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

    def _script_keys(self, subject):
        key = self._key(subject)
        return (key, key + ':erased')

    async def record(self, subject, source, at):
        keys = self._script_keys(subject)
        if source not in SOURCES:
            raise ValueError("unknown source")
        if type(at) is not int or not 0 < at < 2**40:
            raise ValueError("integer UTC epoch seconds required")
        result = await asyncio.wait_for(self.redis.eval(
            RECORD, len(keys), *keys, at, 1 << SOURCES.index(source),
            RETENTION_SECONDS, MAX_EVENT_AGE, MASK_MAX,
        ), TIMEOUT)
        if result == -4:
            return "capacity"
        if result == -3:
            return "disabled"
        if result == -2:
            return "erased_event"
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
        """Delete touch and block pre-erasure events for their acceptance window.

        Later genuinely new events may be recorded. Repeated deletion without
        a new touch is idempotent while the cutoff exists. Production opt-out,
        key rotation, backups and permanent erasure remain separate gates.
        """
        keys = self._script_keys(subject)
        result = await asyncio.wait_for(self.redis.eval(
            ERASE, len(keys), *keys, MAX_EVENT_AGE
        ), TIMEOUT)
        if result not in (0, 1):
            raise ValueError("unexpected fixture erasure response")
        return bool(result)


class GuardedFixtureTouchStore(FixtureTouchStore):
    """Explicit disposable run with an atomic admission budget and kill switch.

    Never initialize a reused run ID. Missing/corrupt control state is an
    error, not permission to reinitialize or collect. No live Redis support.
    """

    @property
    def control_key(self):
        return self.prefix + "control"

    def _script_keys(self, subject):
        return (*super()._script_keys(subject), self.control_key)

    async def initialize(self, cap):
        if type(cap) is not int or not 1 <= cap <= MAX_FIXTURE_ADMISSIONS:
            raise ValueError("invalid fixture admission cap")
        result = await asyncio.wait_for(self.redis.eval("""
if redis.call('EXISTS', KEYS[1]) > 0 then return 0 end
redis.call('HSET', KEYS[1], 'cap', ARGV[1], 'admitted', 0, 'enabled', 0)
return 1
""", 1, self.control_key, cap), TIMEOUT)
        if result != 1:
            raise ValueError("fixture run already initialized")

    async def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("boolean required")
        result = await asyncio.wait_for(self.redis.eval("""
if redis.call('HEXISTS', KEYS[1], 'cap') == 0
  or redis.call('HEXISTS', KEYS[1], 'admitted') == 0
  or redis.call('HEXISTS', KEYS[1], 'enabled') == 0 then return 0 end
redis.call('HSET', KEYS[1], 'enabled', ARGV[1])
return 1
""", 1, self.control_key, int(enabled)), TIMEOUT)
        if result != 1:
            raise ValueError("missing fixture control")
