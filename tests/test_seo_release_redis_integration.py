"""Integration tests against the workflow's disposable loopback Redis 7."""
import os
import unittest

from seo_conversion_release_redis_fixture import claim_fixture_release


@unittest.skipUnless(os.getenv("SEO_DISPOSABLE_REDIS_TEST") == "1",
                     "requires isolated disposable Redis from CI workflow")
class RedisReleaseIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import redis
        cls.client = redis.Redis(host="127.0.0.1", port=16379, db=0,
                                 decode_responses=True, socket_timeout=1)
        cls.client.ping()

    def setUp(self):
        self.client.flushdb()
        self.secret = b"fixture-secret-material-32-bytes-minimum"
        self.group = {f"fixture-user-{i}" for i in range(5)}

    def test_atomic_claim_and_replay_rejection(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-a", self.group))
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-release-b", self.group))

    def test_partial_overlap_rejected_and_disjoint_allowed(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-a", self.group))
        overlap = {"fixture-user-0", "fixture-user-1", "fixture-user-2",
                   "fixture-user-3", "fixture-new"}
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-release-b", overlap))
        disjoint = {f"fixture-other-{i}" for i in range(5)}
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-c", disjoint))

    def test_claim_keys_have_expiry(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-a", self.group,
                                              ttl_seconds=3600))
        keys = list(self.client.scan_iter("nabex:seo:fixture:release:v1:*"))
        self.assertEqual(len(keys), 5)
        self.assertTrue(all(0 < self.client.ttl(key) <= 3600 for key in keys))


if __name__ == "__main__":
    unittest.main()
