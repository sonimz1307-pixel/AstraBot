"""Integration tests against the workflow's disposable loopback Redis 7."""
import os
import subprocess
import time
import unittest

from seo_conversion_release_redis_fixture import claim_fixture_release, delete_fixture_release, MAX_TTL_SECONDS, FIXTURE_REVIEW_HORIZON_SECONDS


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


    def test_duplicate_release_id_blocked_across_disjoint_cohorts(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-global-report-id", self.group))
        disjoint = {f"fixture-disjoint-{i}" for i in range(5)}
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-global-report-id", disjoint))
        active = list(self.client.scan_iter("nabex:seo:fixture:release-id:v1:*"))
        history = list(self.client.scan_iter("nabex:seo:fixture:release-id-history:v1:*"))
        self.assertEqual(len(active), 1)
        self.assertEqual(len(history), 1)

    def test_claim_keys_have_expiry(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-a", self.group,
                                              ttl_seconds=3600))
        keys = list(self.client.scan_iter("nabex:seo:fixture:release:v1:*"))
        self.assertEqual(len(keys), 5)
        self.assertTrue(all(0 < self.client.ttl(key) <= 3600 for key in keys))


    def test_concurrent_overlapping_claims_only_one_wins(self):
        from concurrent.futures import ThreadPoolExecutor
        barrier = __import__("threading").Barrier(8)
        def attempt(i):
            barrier.wait(timeout=3)
            return claim_fixture_release(
                self.client, self.secret, f"fixture-race-{i}", self.group
            )
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(8)))
        self.assertEqual(sum(outcomes), 1)

    def test_aof_survives_container_restart(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-persist-release", self.group,
                                              ttl_seconds=3600))
        keys = list(self.client.scan_iter("nabex:seo:fixture:release:v1:*"))
        self.assertEqual(len(keys), 5)
        subprocess.run(["docker", "restart", "seo-fixture-redis"],
                       check=True, timeout=15, capture_output=True)
        for _ in range(30):
            try:
                self.client.ping()
                break
            except Exception:
                time.sleep(0.25)
        self.assertTrue(self.client.ping())
        keys_after = list(self.client.scan_iter("nabex:seo:fixture:release:v1:*"))
        self.assertEqual(set(keys), set(keys_after))
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-persist-replay", self.group,
                                               ttl_seconds=3600))
        disjoint = {f"fixture-after-restart-{i}" for i in range(5)}
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-persist-release", disjoint,
                                               ttl_seconds=3600))
        release_ids = list(self.client.scan_iter("nabex:seo:fixture:release-id:v1:*"))
        release_history = list(self.client.scan_iter("nabex:seo:fixture:release-id-history:v1:*"))
        self.assertEqual(len(release_ids), 1)
        self.assertEqual(len(release_history), 1)

    def test_delete_leaves_tombstone_and_blocks_delayed_replay(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-delete", self.group,
                                              ttl_seconds=3600))
        self.assertTrue(delete_fixture_release(self.client, self.secret,
                                               self.group, ttl_seconds=3600))
        active = list(self.client.scan_iter("nabex:seo:fixture:release:v1:*"))
        deleted = list(self.client.scan_iter("nabex:seo:fixture:deleted:v1:*"))
        self.assertEqual(active, [])
        self.assertEqual(len(deleted), 5)
        self.assertTrue(all(0 < self.client.ttl(key) <= 3600 for key in deleted))
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-delayed-replay", self.group))

    def test_delete_is_idempotent_and_does_not_exceed_retention(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-delete", self.group))
        self.assertTrue(delete_fixture_release(self.client, self.secret,
                                               self.group, ttl_seconds=60))
        with self.assertRaises(ValueError):
            delete_fixture_release(self.client, self.secret,
                                   self.group, ttl_seconds=MAX_TTL_SECONDS + 1)

    def test_deleted_tombstone_survives_aof_restart(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-before-delete", self.group,
                                              ttl_seconds=3600))
        self.assertTrue(delete_fixture_release(self.client, self.secret,
                                               self.group, ttl_seconds=3600))
        deleted_before = set(self.client.scan_iter("nabex:seo:fixture:deleted:v1:*"))
        self.assertEqual(len(deleted_before), 5)
        subprocess.run(["docker", "restart", "seo-fixture-redis"],
                       check=True, timeout=15, capture_output=True)
        for _ in range(30):
            try:
                self.client.ping()
                break
            except Exception:
                time.sleep(0.25)
        self.assertTrue(self.client.ping())
        deleted_after = set(self.client.scan_iter("nabex:seo:fixture:deleted:v1:*"))
        self.assertEqual(deleted_before, deleted_after)
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-replay-after-restart", self.group))

    def test_redis_failure_fails_closed_for_claim_and_delete(self):
        class Unavailable:
            def eval(self, *args):
                raise TimeoutError("fixture redis unavailable")
        unavailable = Unavailable()
        self.assertFalse(claim_fixture_release(unavailable, self.secret,
                                               "fixture-fail-closed", self.group))
        self.assertFalse(delete_fixture_release(unavailable, self.secret, self.group))

    def test_expired_tombstone_still_requires_review_history(self):
        self.assertTrue(claim_fixture_release(self.client, self.secret,
                                              "fixture-release-expiry", self.group,
                                              ttl_seconds=1))
        self.assertTrue(delete_fixture_release(self.client, self.secret,
                                               self.group, ttl_seconds=1))
        deleted = list(self.client.scan_iter("nabex:seo:fixture:deleted:v1:*"))
        self.assertEqual(len(deleted), 5)
        time.sleep(1.2)
        self.assertEqual(list(self.client.scan_iter("nabex:seo:fixture:deleted:v1:*")), [])
        history = list(self.client.scan_iter("nabex:seo:fixture:history:v1:*"))
        self.assertEqual(len(history), 5)
        self.assertTrue(all(0 < self.client.ttl(key) <= FIXTURE_REVIEW_HORIZON_SECONDS
                            for key in history))
        # Expired operational tombstones do not auto-authorize another release.
        self.assertFalse(claim_fixture_release(self.client, self.secret,
                                               "fixture-reclaim-after-expiry", self.group,
                                               ttl_seconds=60))


if __name__ == "__main__":
    unittest.main()
