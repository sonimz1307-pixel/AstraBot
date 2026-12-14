import unittest

from happywan_queue_guard import assert_happywan_queue_isolated, happywan_queue_conflicts


class HappyWanQueueGuardTests(unittest.TestCase):
    def test_default_queue_is_isolated(self):
        self.assertEqual(happywan_queue_conflicts("happywan"), [])
        assert_happywan_queue_isolated("happywan")

    def test_wan3_queue_is_rejected(self):
        self.assertIn("WAN3_QUEUE_NAME", happywan_queue_conflicts("wan3"))
        with self.assertRaises(RuntimeError):
            assert_happywan_queue_isolated("wan3")


if __name__ == "__main__":
    unittest.main()
