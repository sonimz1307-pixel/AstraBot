import unittest
from datetime import datetime, timedelta, timezone

from seo_conversion_offline import Visit, Registration, Payment, calculate
from telegram_seo_attribution import SEO_SOURCES

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)

def t(day):
    return BASE + timedelta(days=day)

def run(visits=(), registrations=(), payments=(), end=60):
    return calculate(visits, registrations, payments, observed_from=BASE, as_of=t(end))

def pay(order, user, day, amount=19900, state="applied", provider="tbank"):
    return Payment(provider, order, user, t(day), amount, state)


class ConversionTests(unittest.TestCase):
    def test_empty(self):
        r = run()
        self.assertEqual(set(r["sources"]), SEO_SOURCES)
        self.assertTrue(all(v == 0 for v in r["totals"].values()))
        self.assertFalse(r["refunds_included"])
        self.assertFalse(r["profit_available"])

    def test_first_touch_and_repeated_starts(self):
        visits = [Visit("a", "models", t(3)), Visit("a", "video", t(1)),
                  Visit("a", "video", t(1))]
        r = run(visits, [Registration("a", t(2))], [pay("o", "a", 3)])
        self.assertEqual(r["sources"]["video"]["observed_users"], 1)
        self.assertEqual(r["sources"]["video"]["verified_new_registrations"], 1)
        self.assertEqual(r["sources"]["video"]["gross_confirmed_kopecks"], 19900)
        self.assertEqual(r["sources"]["models"]["observed_users"], 0)

    def test_existing_and_unknown_registration(self):
        r = run([Visit("a", "home", t(2)), Visit("b", "home", t(3))],
                [Registration("a", t(-5))])
        row = r["sources"]["home"]
        self.assertEqual(row["known_existing_users"], 1)
        self.assertEqual(row["registration_unknown"], 1)
        self.assertEqual(row["verified_new_registrations"], 0)

    def test_confirmed_only_deduplicated_and_exact_money(self):
        a = pay("1", "a", 2, 101)
        r = run([Visit("a", "home", t(1))], payments=[
            a, a, pay("2", "a", 3, 202),
            pay("3", "a", 3, state="pending"),
            pay("4", "a", 3, state="canceled"),
            pay("1", "a", 2, 303, provider="other")])
        self.assertEqual(r["totals"]["buyers"], 1)
        self.assertEqual(r["totals"]["confirmed_orders"], 3)
        self.assertEqual(r["totals"]["gross_confirmed_kopecks"], 606)

    def test_no_retroactive_or_expired_attribution(self):
        r = run([Visit("a", "home", t(5)), Visit("a", "models", t(40))],
                payments=[pay("1", "a", 4), pay("2", "a", 35),
                          pay("3", "a", 41), pay("4", "a", 34)])
        self.assertEqual(r["totals"]["confirmed_orders"], 1)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 3)

    def test_unresolved_and_ambiguous(self):
        r = run([Visit(None, "home", t(1)), Visit("a", "home", t(1)),
                 Visit("a", "video", t(1))],
                payments=[pay("1", None, 2), pay("2", "a", 2), pay("3", "b", 2)])
        self.assertEqual(r["unresolved_visit_events"], 1)
        self.assertEqual(r["ambiguous_first_touch_users"], 1)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 3)
        self.assertEqual(r["totals"]["buyers"], 0)

    def test_conflicting_order_rejected(self):
        with self.assertRaisesRegex(ValueError, "conflicting confirmed"):
            run(payments=[pay("1", "a", 2, 100), pay("1", "a", 2, 200)])

    def test_conflicting_registration_rejected(self):
        with self.assertRaisesRegex(ValueError, "conflicting registration"):
            run(registrations=[Registration("a", t(1)), Registration("a", t(2))])

    def test_time_window_and_maturity(self):
        r = run([Visit("a", "home", t(0)), Visit("b", "home", t(25)),
                 Visit("c", "home", t(-1)), Visit("d", "home", t(31))],
                payments=[pay("1", "a", 30), pay("2", "a", 29)], end=31)
        self.assertEqual(r["totals"]["observed_users"], 2)
        self.assertEqual(r["mature_attributed_users"], 1)
        self.assertEqual(r["totals"]["confirmed_orders"], 1)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 1)

    def test_registration_outside_window(self):
        r = run([Visit("a", "home", t(1))], [Registration("a", t(31))])
        self.assertEqual(r["totals"]["registration_after_window"], 1)
        self.assertEqual(r["totals"]["verified_new_registrations"], 0)

    def test_bad_inputs(self):
        for p in (pay("1", "a", 1, 1.5), pay("2", "a", 1, True),
                  pay("3", "a", 1, -1), pay("4", "a", 1, state="refunded")):
            with self.subTest(p=p), self.assertRaises(ValueError):
                run(payments=[p])
        with self.assertRaises(ValueError):
            run([Visit("a", "invalid", t(1))])
        with self.assertRaises(ValueError):
            run([Visit("a", "home", datetime(2026, 1, 1))])

    def test_output_contains_no_customer_or_order_ids(self):
        r = run([Visit("fixture-customer", "home", t(1))],
                payments=[pay("fixture-order", "fixture-customer", 2)])
        self.assertNotIn("fixture-customer", repr(r))
        self.assertNotIn("fixture-order", repr(r))


if __name__ == "__main__":
    unittest.main()
