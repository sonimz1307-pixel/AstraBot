import unittest
from datetime import datetime, timedelta, timezone

from seo_conversion_offline import Visit, Payment, Refund, calculate
from seo_conversion_identity_offline import (
    Subject, LinkProof, SubjectVisit, SubjectPayment, calculate_linked,
)

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)

def t(day):
    return BASE + timedelta(days=day)

def pay(order="o", customer="a", day=2, amount=10000, provider="tbank"):
    return Payment(provider, order, customer, t(day), amount, "applied")

def refund(ref="r", order="o", day=3, amount=2500, provider="tbank", state="confirmed"):
    return Refund(provider, ref, order, t(day), amount, state)

def run(refunds=None, payments=None, end=60):
    return calculate([Visit("a", "video", t(1)), Visit("a", "models", t(3))],
                     [], [pay()] if payments is None else payments,
                     observed_from=BASE, as_of=t(end), refunds=refunds)


class RefundTests(unittest.TestCase):
    def test_missing_feed_not_zero(self):
        r = run()
        self.assertFalse(r["refunds_included"])
        self.assertFalse(r["refund_coverage_verified"])
        self.assertIsNone(r["unmatched_confirmed_refunds"])
        self.assertNotIn("net_after_observed_refunds_kopecks", r["totals"])

    def test_empty_feed_not_proof_of_completeness(self):
        r = run([])
        self.assertTrue(r["refunds_included"])
        self.assertFalse(r["refund_coverage_verified"])
        self.assertEqual(r["totals"]["net_after_observed_refunds_kopecks"], 10000)
        self.assertFalse(r["profit_available"])

    def test_partial_refund_duplicate_and_late(self):
        a = refund()
        r = run([a, a, refund("late", day=45, amount=1111)])
        row = r["sources"]["video"]
        self.assertEqual(row["confirmed_refunds"], 2)
        self.assertEqual(row["observed_refund_kopecks"], 3611)
        self.assertEqual(row["net_after_observed_refunds_kopecks"], 6389)
        self.assertEqual(row["fully_refunded_orders"], 0)
        self.assertEqual(r["sources"]["models"]["observed_refund_kopecks"], 0)

    def test_full_refund_does_not_erase_purchase_event(self):
        r = run([refund(amount=10000)])
        self.assertEqual(r["totals"]["buyers"], 1)
        self.assertEqual(r["totals"]["confirmed_orders"], 1)
        self.assertEqual(r["totals"]["fully_refunded_orders"], 1)
        self.assertEqual(r["totals"]["net_after_observed_refunds_kopecks"], 0)

    def test_pending_canceled_and_cutoff(self):
        r = run([refund(state="pending"), refund("r2", state="canceled"),
                 refund("r3", day=60)])
        self.assertEqual(r["totals"]["confirmed_refunds"], 0)

    def test_unmatched_and_unattributed_separate(self):
        r = run([refund(order="other"), refund("r2", order="u", amount=1000),
                 refund("r3", provider="other")],
                [pay(), pay(order="u", customer=None)])
        self.assertEqual(r["unmatched_confirmed_refunds"]["confirmed_refunds"], 2)
        self.assertEqual(r["unmatched_confirmed_refunds"]["observed_refund_kopecks"], 5000)
        self.assertEqual(r["unattributed_payments"]["net_after_observed_refunds_kopecks"], 9000)
        self.assertEqual(r["totals"]["net_after_observed_refunds_kopecks"], 10000)

    def test_duplicate_ids_across_providers_are_distinct(self):
        r = run([refund(), refund(provider="other")], [pay(), pay(provider="other")])
        self.assertEqual(r["totals"]["confirmed_refunds"], 2)
        self.assertEqual(r["totals"]["net_after_observed_refunds_kopecks"], 15000)

    def test_overrefund_rejected(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            run([refund(amount=6000), refund("r2", amount=5000)])

    def test_conflicting_refund_rejected(self):
        with self.assertRaisesRegex(ValueError, "conflicting"):
            run([refund(), refund(amount=1)])

    def test_refund_before_purchase_rejected(self):
        with self.assertRaisesRegex(ValueError, "precedes"):
            run([refund(day=1)])

    def test_invalid_refund_amount_and_state(self):
        for item in (refund(amount=0), refund(amount=-1), refund(amount=True),
                     refund(amount=1.5), refund(state="unknown")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                run([item])

    def test_linked_adapter_and_no_identifiers_in_output(self):
        tg, web = Subject("telegram", "fixture-tg"), Subject("workspace", "fixture-web")
        proofs = [LinkProof(s, "fixture-person", BASE, BASE) for s in (tg, web)]
        r = calculate_linked([SubjectVisit(tg, "home", t(1))], [],
                [SubjectPayment("tbank", "fixture-order", web, t(2), 10000, "applied")],
                proofs, observed_from=BASE, as_of=t(60),
                refunds=[refund("fixture-refund", "fixture-order")])
        self.assertEqual(r["sources"]["home"]["net_after_observed_refunds_kopecks"], 7500)
        self.assertNotIn("fixture-", repr(r))
