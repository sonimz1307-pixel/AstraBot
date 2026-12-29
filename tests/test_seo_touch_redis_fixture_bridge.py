"""End-to-end synthetic tests using the disposable CI Redis only."""
import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from telegram_seo_attribution import seo_start_source
from seo_touch_redis_fixture import FixtureTouchStore
from seo_conversion_redis_fixture_bridge import report_from_fixture_touches, MAX_SUBJECTS
from seo_conversion_identity_offline import (
    Subject, LinkProof, SubjectRegistration, SubjectPayment, SubjectExpense,
)
from seo_conversion_offline import Refund


@unittest.skipUnless(os.getenv("SEO_DISPOSABLE_REDIS_TEST") == "1", "isolated Redis opt-in only")
class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from redis.asyncio import Redis
        self.redis = Redis(host="127.0.0.1", port=16379, db=0, socket_timeout=1)
        await self.redis.ping()
        self.store = FixtureTouchStore(self.redis, secret=b"fixture-test-secret-" * 2,
                                       run_id=uuid4().hex)
        self.now = int((await self.redis.time())[0])
        self.base = datetime.fromtimestamp(self.now - 120, timezone.utc)
        self.tg = Subject("telegram", "fixture-a")
        self.web = Subject("workspace", "fixture-web")
        self.proofs = [LinkProof(s, "fixture-person", self.base, self.base)
                       for s in (self.tg, self.web)]

    async def asyncTearDown(self):
        async for key in self.redis.scan_iter(match=self.store.prefix + "*"):
            await self.redis.delete(key)
        await self.redis.aclose()

    def t(self, seconds):
        return self.base + timedelta(seconds=seconds)

    async def start(self, text="/start seo_video", subject="fixture-a", offset=10):
        source = seo_start_source(text)
        if source is not None:
            return await self.store.record(subject, source, int(self.t(offset).timestamp()))
        return None

    async def report(self, subjects=("fixture-a",), registrations=(), payments=(),
                     proofs=None, refunds=None, expenses=None):
        return await report_from_fixture_touches(
            self.store, subjects, registrations, payments,
            self.proofs if proofs is None else proofs, observed_from=self.base,
            as_of=self.t(120), refunds=refunds, expenses=expenses)

    async def test_complete_cross_channel_financial_flow(self):
        await self.start()
        await self.start()
        await self.start("/start seo_home", offset=20)
        p = SubjectPayment("tbank", "fixture-order", self.web, self.t(40), 10000, "applied")
        refund = Refund("tbank", "fixture-refund", "fixture-order", self.t(50), 2000, "confirmed")
        costs = [
            SubjectExpense("fixture-ledger", "fixture-generation", "generation",
                           self.t(60), 1000, "confirmed", subject=self.web),
            SubjectExpense("fixture-ledger", "fixture-fee", "payment_fee",
                           self.t(60), 300, "confirmed", provider="tbank", order="fixture-order"),
            SubjectExpense("fixture-ledger", "fixture-reward", "partner_reward",
                           self.t(70), 500, "confirmed", provider="tbank", order="fixture-order"),
        ]
        r = await self.report(subjects=("fixture-a", "fixture-a"),
            registrations=[SubjectRegistration(self.web, self.t(30))],
            payments=[p, p], refunds=[refund, refund], expenses=costs+costs)
        row = r["sources"]["video"]
        expected = {"observed_users": 1, "verified_new_registrations": 1, "buyers": 1,
                    "confirmed_orders": 1, "gross_confirmed_kopecks": 10000,
                    "observed_refund_kopecks": 2000, "observed_expenses_kopecks": 1800,
                    "provisional_cash_contribution_kopecks": 6200}
        for key, value in expected.items():
            self.assertEqual(row[key], value, key)
        self.assertEqual(r["totals"]["buyers"], 1)
        self.assertEqual(r["sources"]["home"]["observed_users"], 0)
        self.assertEqual(r["touch_snapshot"]["requested_fixture_subjects"], 1)
        self.assertFalse(r["profit_available"])
        self.assertFalse(r["touch_snapshot"]["coverage_verified"])
        self.assertNotIn("fixture-", repr(r))

    async def test_tied_sources_not_allocated(self):
        await asyncio.gather(self.start(), self.start("/start seo_home"))
        p = SubjectPayment("tbank", "fixture-order", self.web, self.t(40), 10000, "applied")
        r = await self.report(payments=[p])
        self.assertEqual(r["ambiguous_first_touch_users"], 1)
        self.assertEqual(r["totals"]["confirmed_orders"], 0)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 1)

    async def test_erasure_and_missing_touch_remain_unknown(self):
        await self.start()
        await self.store.erase("fixture-a")
        p = SubjectPayment("tbank", "fixture-order", self.web, self.t(40), 10000, "applied")
        r = await self.report(subjects=("fixture-a", "fixture-missing"), payments=[p])
        self.assertEqual(r["touch_snapshot"]["missing_or_expired"], 2)
        self.assertEqual(r["unattributed_payments"]["gross_confirmed_kopecks"], 10000)

    async def test_unverified_link_does_not_assign_payment(self):
        await self.start()
        p = SubjectPayment("tbank", "fixture-order", self.web, self.t(40), 10000, "applied")
        r = await self.report(payments=[p], proofs=[self.proofs[0]])
        self.assertEqual(r["sources"]["video"]["observed_users"], 1)
        self.assertEqual(r["totals"]["confirmed_orders"], 0)
        self.assertEqual(r["unattributed_payments"]["confirmed_orders"], 1)

    async def test_referrals_not_counted_as_seo(self):
        self.assertIsNone(await self.start("/start partner_fixture"))
        r = await self.report()
        self.assertEqual(r["totals"]["observed_users"], 0)
        self.assertEqual(r["touch_snapshot"]["missing_or_expired"], 1)

    async def test_corrupt_snapshot_rejected(self):
        await self.redis.set(self.store._key("fixture-a"), "corrupt")
        with self.assertRaises(ValueError):
            await self.report()

    async def test_bounds_and_fixture_identity_validation(self):
        with self.assertRaises(ValueError):
            await self.report(subjects=["fixture-a"] * (MAX_SUBJECTS + 1))
        with self.assertRaises(ValueError):
            await self.report(subjects=("fixture-a", "123456"))

    async def test_missing_financial_feed_not_zero(self):
        await self.start()
        r = await self.report()
        self.assertFalse(r["refunds_included"])
        self.assertFalse(r["expenses_included"])
        self.assertNotIn("provisional_cash_contribution_kopecks", r["totals"])
