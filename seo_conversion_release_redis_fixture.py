"""Synthetic-only Redis release guard; never wired to a live report route.

Stores keyed contributor fingerprints only. A single Lua script atomically
claims all contributors for a release; any overlap rejects the whole release.
All claims expire within 60 days. The caller must supply a dedicated isolated
Redis client and a secret fixture HMAC key. This is not a production approval.
"""
import hashlib
import hmac
import re

MAX_TTL_SECONDS = 60 * 24 * 60 * 60
LUA_CLAIM = """
for i, key in ipairs(KEYS) do
  if redis.call('EXISTS', key) == 1 then
    return 0
  end
end
for i, key in ipairs(KEYS) do
  redis.call('SET', key, ARGV[1], 'EX', ARGV[2], 'NX')
end
return 1
"""


def contributor_key(secret, contributor_id, *, namespace="nabex:seo:fixture:release:v1"):
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("fixture secret must be at least 32 bytes")
    if not isinstance(contributor_id, str) or not contributor_id.startswith("fixture-"):
        raise ValueError("fixture contributor required")
    digest = hmac.new(secret, contributor_id.encode("utf-8"), hashlib.sha256).hexdigest()
    if not re.fullmatch(r"[a-z0-9:_-]{1,100}", namespace):
        raise ValueError("invalid namespace")
    return f"{namespace}:{digest}"


def claim_fixture_release(redis, secret, release_id, contributor_ids, *, ttl_seconds=MAX_TTL_SECONDS):
    """Return False on any previously claimed contributor; fail closed on errors."""
    if not isinstance(release_id, str) or not release_id.startswith("fixture-"):
        raise ValueError("fixture release id required")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("TTL must be between 1 second and 60 days")
    if not isinstance(contributor_ids, (set, frozenset)) or not contributor_ids:
        raise ValueError("non-empty fixture contributor set required")
    keys = sorted({contributor_key(secret, item) for item in contributor_ids})
    try:
        result = redis.eval(LUA_CLAIM, len(keys), *keys, release_id, ttl_seconds)
    except Exception:
        return False
    return result == 1
