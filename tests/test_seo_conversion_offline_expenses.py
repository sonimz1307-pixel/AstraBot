import unittest
from datetime import datetime, timedelta, timezone

from seo_conversion_offline import Visit, Payment, Refund, Expense, calculate
from seo_conversion_identity_offline import (
    Subject, LinkProof, SubjectVisit, SubjectExpense, calculate_linked,
)

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)

def t(day):
    return BASE + timedelta(days=day)

def cost(event="g", category="generation", amount=1000, day=3,
         customer="a", provider=None, order=None, state="confirmed", ledger="ledger"):
    return Expense(ledger, event, category, t(day), amount, state, customer, provider, order)

def bound(event="f", category="payment_fee", amount=300, day=3, order="o", provider="tbank"):
    return cost(event, category, amount, day, None, provider, order)

def run(expenses=None, refunds=(), visits=None, payments=None):
    return calculate(
        [Visit("a", "video", t(1)), Visit("b", "home", t(2))] if visits is None else visits, [],
        [Payment("tbank", "o", "a", t(2), 10000, "applied")] if payments is None else payments,
        observed_from=BASE, as_of=t(60), refunds=refunds, expenses=expenses)


class ExpenseTests(unittest.TestCase):
    def test_missing_cost_feed_has_no_contribution(self):
        r = run()
        self.assertFalse(r["expenses_included"])
        self.assertNotIn("provisional_cash_contribution_kopecks", r["totals"])
        self.assertFalse(r["profit_available"])

    def test_missing_refund_feed_has_no_contribution(self):
        r = run([cost()], refunds=None)
        self.assertEqual(r["totals"]["observed_expenses_kopecks"], 1000)
        self.assertNotIn("provisional_cash_contribution_kopecks", r["totals"])

    def test_empty_feeds_not_verified(self):
        r = run([])
        self.assertEqual(r["totals"]["provisional_cash_contribution_kopecks"], 10000)
        self.assertFalse(r["expense_coverage_verified"])
        self.assertFalse(r["refund_coverage_verified"])
        self.assertFalse(r["profit_available"])

    def test_costs_refunds_and_nonbuyer(self):
        r = run([cost(), bound(), bound("p", "partner_reward", 500, day=45),
                 cost("other", "other_direct", 200), cost("nonbuyer", customer="b", amount=400)],
                refunds=[Refund("tbank", "r", "o", t(4), 2000, "confirmed")])
        self.assertEqual(r["sources"]["video"]["provisional_cash_contribution_kopecks"], 6000)
        self.assertEqual(r["sources"]["home"]["provisional_cash_contribution_kopecks"], -400)
        self.assertEqual(r["totals"]["provisional_cash_contribution_kopecks"], 5600)
        self.assertEqual(r["totals"]["observed_expenses_kopecks"], 2400)

    def test_duplicates_and_ledger_namespace(self):
        a = cost()
        r = run([a, a, cost(ledger="other")])
        self.assertEqual(r["totals"]["confirmed_expenses"], 2)
        self.assertEqual(r["totals"]["observed_generation_kopecks"], 2000)

    def test_conflicting_expense(self):
        with self.assertRaisesRegex(ValueError, "conflicting confirmed expense"):
            run([cost(), cost(amount=9)])

    def test_unmatched_and_unattributed_separated(self):
        payments = [Payment("tbank", "o", None, t(2), 10000, "applied")]
        r = run([cost(customer=None), cost("late", day=31), bound(order="unknown"),
                 bound("known")], payments=payments)
        self.assertEqual(r["unmatched_confirmed_expenses"]["observed_expenses_kopecks"], 2300)
        self.assertEqual(r["unattributed_payments"]["observed_expenses_kopecks"], 300)
        self.assertEqual(r["totals"]["observed_expenses_kopecks"], 0)

    def test_pending_canceled_and_cutoff(self):
        r = run([cost(state="pending"), cost("c", state="canceled"), cost("future", day=60)])
        self.assertEqual(r["totals"]["confirmed_expenses"], 0)

    def test_order_bound_not_reattributed(self):
        r = run([bound(day=45)], visits=[Visit("a", "video", t(1)), Visit("a", "home", t(40))])
        self.assertEqual(r["sources"]["video"]["observed_payment_fee_kopecks"], 300)
        self.assertEqual(r["sources"]["home"]["observed_payment_fee_kopecks"], 0)

    def test_invalid_inputs(self):
        for e in (cost(amount=True), cost(amount=0), cost(amount=-1), cost(amount=1.5),
                  cost(category="unknown"), cost(state="reversed"), cost(category="payment_fee"),
                  cost(provider="tbank", order="o"), bound(day=1)):
            with self.subTest(e=e), self.assertRaises(ValueError):
                run([e])

    def test_linked_adapter_and_no_identifiers_in_output(self):
        tg, web = Subject("telegram", "fixture-tg"), Subject("workspace", "fixture-web")
        proofs = [LinkProof(s, "fixture-person", BASE, BASE) for s in (tg, web)]
        r = calculate_linked([SubjectVisit(tg, "video", t(1))], [], [], proofs,
            observed_from=BASE, as_of=t(60), refunds=[],
            expenses=[SubjectExpense("ledger", "fixture-event", "generation",
                                      t(2), 123, "confirmed", subject=web)])
        self.assertEqual(r["totals"]["provisional_cash_contribution_kopecks"], -123)
        self.assertNotIn("fixture-", repr(r))
        self.assertFalse(r["expense_reversals_included"])
