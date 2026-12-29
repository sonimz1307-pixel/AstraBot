import unittest
from app.services.partner_cutover import reward_route


class PartnerCutoverTests(unittest.TestCase):
    cutoff = "2026-12-20T18:00:00Z"

    def test_before(self):
        self.assertEqual(reward_route("2026-12-20T17:59:59.999999Z", self.cutoff), "rub")

    def test_at_boundary(self):
        self.assertEqual(reward_route(self.cutoff, self.cutoff), "tokens")

    def test_after(self):
        self.assertEqual(reward_route("2026-12-20T18:00:01Z", self.cutoff), "tokens")

    def test_timezone_equivalence(self):
        self.assertEqual(reward_route("2026-12-20T22:00:00+04:00", self.cutoff), "tokens")

    def test_invalid(self):
        for value in (None, "", "invalid", "2026-12-20T18:00:00"):
            with self.subTest(value=value):
                self.assertEqual(reward_route(value, self.cutoff), "review")
                self.assertEqual(reward_route(self.cutoff, value), "review")


if __name__ == "__main__":
    unittest.main()
