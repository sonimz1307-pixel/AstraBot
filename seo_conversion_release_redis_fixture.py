"""Synthetic-only Redis release guard; never wired to a live report route."""
import hashlib
import hmac
import re

MAX_TTL_SECONDS = 60 * 24 * 60 * 60
# Fixture-only review horizon. A real retention period requires governance approval.
FIXTURE_REVIEW_HORIZON_SECONDS = 365 * 24 * 60 * 60
LUA_CLAIM = """
local n = tonumber(ARGV[3])
local release_key = KEYS[3*n+1]
local release_history_key = KEYS[3*n+2]
if redis.call('EXISTS', release_key) == 1
    or redis.call('EXISTS', release_history_key) == 1 then
  return 0
end
for i = 1, n do
  if redis.call('EXISTS', KEYS[i]) == 1
      or redis.call('EXISTS', KEYS[i+n]) == 1
      or redis.call('EXISTS', KEYS[i+2*n]) == 1 then
    return 0
  end
end
for i = 1, n do
  redis.call('SET', KEYS[i], ARGV[1], 'EX', ARGV[2], 'NX')
  redis.call('SET', KEYS[i+2*n], 'review-required', 'EX', ARGV[4], 'NX')
end
redis.call('SET', release_key, ARGV[1], 'EX', ARGV[2], 'NX')
redis.call('SET', release_history_key, 'review-required', 'EX', ARGV[4], 'NX')
return 1
"""
LUA_DELETE = """
local n = tonumber(ARGV[2])
for i = 1, n do
  redis.call('SET', KEYS[i+n], 'deleted', 'EX', ARGV[1])
  redis.call('DEL', KEYS[i])
end
return n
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


def _release_id_keys(secret, release_id):
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("fixture secret must be at least 32 bytes")
    if not isinstance(release_id, str) or not release_id.startswith("fixture-"):
        raise ValueError("fixture release id required")
    digest = hmac.new(secret, release_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return (f"nabex:seo:fixture:release-id:v1:{digest}",
            f"nabex:seo:fixture:release-id-history:v1:{digest}")


def _keys(secret, contributor_ids):
    if not isinstance(contributor_ids, (set, frozenset)) or not contributor_ids:
        raise ValueError("non-empty fixture contributor set required")
    active = sorted({contributor_key(secret, item) for item in contributor_ids})
    deleted = [key.replace(":release:v1:", ":deleted:v1:") for key in active]
    history = [key.replace(":release:v1:", ":history:v1:") for key in active]
    return active, deleted, history


def claim_fixture_release(redis, secret, release_id, contributor_ids, *, ttl_seconds=MAX_TTL_SECONDS):
    if not isinstance(release_id, str) or not release_id.startswith("fixture-"):
        raise ValueError("fixture release id required")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("TTL must be between 1 second and 60 days")
    active, deleted, history = _keys(secret, contributor_ids)
    release_key, release_history_key = _release_id_keys(secret, release_id)
    try:
        keys = active + deleted + history + [release_key, release_history_key]
        return redis.eval(LUA_CLAIM, len(keys), *keys, release_id, ttl_seconds,
                          len(active), FIXTURE_REVIEW_HORIZON_SECONDS) == 1
    except Exception:
        return False


def delete_fixture_release(redis, secret, contributor_ids, *, ttl_seconds=MAX_TTL_SECONDS):
    """Delete active claims and retain bounded tombstones against delayed replay."""
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("TTL must be between 1 second and 60 days")
    active, deleted, _history = _keys(secret, contributor_ids)
    try:
        return redis.eval(LUA_DELETE, len(active) + len(deleted),
                          *(active + deleted), ttl_seconds, len(active)) == len(active)
    except Exception:
        return False
