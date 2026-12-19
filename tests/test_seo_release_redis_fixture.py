"""Synthetic tests for the isolated Redis release guard; no live Redis."""
import unittest
from seo_conversion_release_redis_fixture import (
    MAX_TTL_SECONDS, LUA_CLAIM, claim_fixture_release, contributor_key,
)


class FakeRedis:
    def __init__(self):
        self.claimed = set()
        self.calls = 0

    def eval(self, script, numkeys, *args):
        self.calls += 1
        self.assert_script = script
        keys, release, ttl = args[:numkeys], args[numkeys], int(args[numkeys + 1])
        if any(k in self.claimed for k in keys):
            return 0
        self.claimed.update(keys)
        self.last_ttl = ttl
        self.last_release = release
        return 1


class BrokenRedis:
    def eval(self, *args):
        raise TimeoutError("fixture timeout")


class RedisReleaseGuardTests(unittest.TestCase):
    def setUp(self):
        self.secret = b"fixture-secret-material-32-bytes-minimum"
        self.redis = FakeRedis()
        self.members = {f"fixture-user-{i}" for i in range(5)}

    def test_atomic_first_claim_and_repeat_rejected(self):
        self.assertTrue(claim_fixture_release(self.redis, self.secret, "fixture-r1", self.members))
        self.assertFalse(claim_fixture_release(self.redis, self.secret, "fixture-r2", self.members))
        self.assertEqual(self.redis.calls, 2)
        self.assertIn("EXISTS", self.redis.assert_script)
        self.assertIn("'EX'", self.redis.assert_script)

    def test_partial_overlap_rejected(self):
        self.assertTrue(claim_fixture_release(self.redis, self.secret, "fixture-r1", self.members))
        overlapping = {"fixture-user-0", "fixture-user-1", "fixture-user-2",
                       "fixture-user-3", "fixture-new"}
        self.assertFalse(claim_fixture_release(self.redis, self.secret, "fixture-r2", overlapping))

    def test_disjoint_group_allowed(self):
        self.assertTrue(claim_fixture_release(self.redis, self.secret, "fixture-r1", self.members))
        other = {f"fixture-other-{i}" for i in range(5)}
        self.assertTrue(claim_fixture_release(self.redis, self.secret, "fixture-r2", other))


    def test_duplicate_release_id_blocked_for_disjoint_contributors(self):
        self.assertTrue(claim_fixture_release(self.redis, self.secret,
                                              "fixture-same-report", self.members))
        other = {f"fixture-other-{i}" for i in range(5)}
        self.assertFalse(claim_fixture_release(self.redis, self.secret,
                                               "fixture-same-report", other))

    def test_ttl_is_bounded_to_sixty_days(self):
        self.assertTrue(claim_fixture_release(self.redis, self.secret, "fixture-r1",
                                              self.members, ttl_seconds=MAX_TTL_SECONDS))
        self.assertEqual(self.redis.last_ttl, 60 * 24 * 60 * 60)
        with self.assertRaises(ValueError):
            claim_fixture_release(self.redis, self.secret, "fixture-r2", self.members,
                                  ttl_seconds=MAX_TTL_SECONDS + 1)
        with self.assertRaises(ValueError):
            claim_fixture_release(self.redis, self.secret, "fixture-r2", self.members,
                                  ttl_seconds=0)

    def test_no_raw_ids_in_redis_keys(self):
        key = contributor_key(self.secret, "fixture-user-123")
        self.assertNotIn("fixture-user-123", key)
        self.assertEqual(len(key.rsplit(":", 1)[-1]), 64)

    def test_reject_live_ids_and_bad_secret(self):
        with self.assertRaises(ValueError):
            contributor_key(self.secret, "customer-123")
        with self.assertRaises(ValueError):
            contributor_key(b"short", "fixture-user-1")

    def test_redis_error_fails_closed(self):
        self.assertFalse(claim_fixture_release(BrokenRedis(), self.secret,
                                               "fixture-r1", self.members))

    def test_empty_or_invalid_release_rejected(self):
        with self.assertRaises(ValueError):
            claim_fixture_release(self.redis, self.secret, "live-r1", self.members)
        with self.assertRaises(ValueError):
            claim_fixture_release(self.redis, self.secret, "fixture-r1", set())


if __name__ == "__main__":
    unittest.main()
