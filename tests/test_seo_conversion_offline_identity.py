import unittest
from datetime import datetime, timedelta, timezone

from seo_conversion_identity_offline import (
    Subject, LinkProof, FixtureIdentityIndex, SubjectVisit,
    SubjectRegistration, SubjectPayment, calculate_linked,
)

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)

def t(day):
    return BASE + timedelta(days=day)

TG = Subject("telegram", "fixture-123")
WEB = Subject("workspace", "fixture-123")

def proof(subject, customer, verified=0, begin=0, end=None):
    return LinkProof(subject, customer, t(verified), t(begin),
                     None if end is None else t(end))


class IdentityTests(unittest.TestCase):
    def test_namespace_collision_does_not_merge(self):
        index = FixtureIdentityIndex([proof(TG, "a"), proof(WEB, "b")], as_of=t(20))
        self.assertEqual(index.resolve(TG, t(2)), "a")
        self.assertEqual(index.resolve(WEB, t(2)), "b")

    def test_unlinked_subject_remains_unknown(self):
        index = FixtureIdentityIndex([proof(TG, "a")], as_of=t(20))
        self.assertIsNone(index.resolve(WEB, t(2)))
        self.assertIsNone(index.resolve(None, t(2)))

    def test_duplicate_proof_not_ambiguous(self):
        p = proof(TG, "a")
        index = FixtureIdentityIndex([p, p], as_of=t(20))
        self.assertEqual(index.resolve(TG, t(2)), "a")

    def test_conflicting_links_fail_closed(self):
        index = FixtureIdentityIndex([proof(TG, "a"), proof(TG, "b")], as_of=t(20))
        self.assertIsNone(index.resolve(TG, t(2)))

    def test_validity_boundaries(self):
        index = FixtureIdentityIndex([proof(TG, "a", begin=1, end=5),
                                      proof(TG, "b", begin=5)], as_of=t(20))
        self.assertIsNone(index.resolve(TG, t(0)))
        self.assertEqual(index.resolve(TG, t(1)), "a")
        self.assertEqual(index.resolve(TG, t(5)), "b")
        self.assertIsNone(index.resolve(TG, t(20)))

    def test_future_verification_not_used(self):
        p = proof(TG, "a", verified=21)
        index = FixtureIdentityIndex([p], as_of=t(20))
        self.assertIsNone(index.resolve(TG, t(2)))

    def test_late_link_requires_explicit_prior_validity(self):
        p = proof(TG, "a", verified=10, begin=10)
        index = FixtureIdentityIndex([p], as_of=t(20))
        self.assertIsNone(index.resolve(TG, t(2)))
        self.assertEqual(index.resolve(TG, t(11)), "a")
        prior = proof(TG, "a", verified=10, begin=1)
        self.assertEqual(FixtureIdentityIndex([prior], as_of=t(20)).resolve(TG, t(2)), "a")

    def test_cross_channel_conversion_and_privacy(self):
        p = SubjectPayment("tbank", "fixture-order", WEB, t(3), 19900, "applied")
        r = calculate_linked([SubjectVisit(TG, "video", t(1)),
                              SubjectVisit(WEB, "home", t(2))],
                             [SubjectRegistration(WEB, t(2))], [p, p],
                             [proof(TG, "fixture-person"), proof(WEB, "fixture-person")],
                             observed_from=BASE, as_of=t(40))
        self.assertEqual(r["totals"]["observed_users"], 1)
        self.assertEqual(r["totals"]["verified_new_registrations"], 1)
        self.assertEqual(r["sources"]["video"]["gross_confirmed_kopecks"], 19900)
        self.assertEqual(r["totals"]["confirmed_orders"], 1)
        self.assertNotIn("fixture-", repr(r))

    def test_unresolved_registration_and_purchase_not_guessed(self):
        r = calculate_linked([SubjectVisit(TG, "home", t(1))],
                             [SubjectRegistration(WEB, t(2))],
                             [SubjectPayment("tbank", "order", WEB, t(3), 100, "applied")],
                             [proof(TG, "a")], observed_from=BASE, as_of=t(40))
        self.assertEqual(r["totals"]["registration_unknown"], 1)
        self.assertEqual(r["unresolved_registration_records"], 1)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 1)

    def test_invalid_proof_rejected(self):
        for p in (proof(Subject("email", "x"), "a"), proof(TG, "a", begin=5, end=5)):
            with self.assertRaises(ValueError):
                FixtureIdentityIndex([p], as_of=t(20))
