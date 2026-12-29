"""Synthetic privacy policy checks: no live data or runtime wiring."""
import unittest
from datetime import datetime, timedelta, timezone

from seo_conversion_offline import Visit, Payment, Refund, Expense, calculate
from seo_conversion_privacy_fixture import project_private_fixture, MONEY_FIELDS

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)
AT = BASE + timedelta(days=1)


def sample(users=10, buyers=5, refunds=5):
    visits = [Visit(f"fixture-{i}", "video", AT) for i in range(users)]
    payments = [Payment("tbank", f"fixture-order-{i}", f"fixture-{i}",
                        AT, 10000, "applied") for i in range(buyers)]
    returns = [Refund("tbank", f"fixture-refund-{i}", f"fixture-order-{i}",
                      AT, 100, "confirmed") for i in range(refunds)]
    expenses = [
        Expense("fixture-ledger", f"fixture-gen-{i}", "generation", AT,
                200, "confirmed", customer=f"fixture-{i}") for i in range(users)
    ]
    d = calculate(visits, [], payments, observed_from=BASE,
                  as_of=BASE+timedelta(days=2), refunds=returns, expenses=expenses)
    d["identity_mode"] = "explicit_fixture_proof_only"
    d["touch_snapshot"] = {"coverage_verified": False, "missing_or_expired": 0}
    return d


class PrivacyTests(unittest.TestCase):
    def row(self, data, evidence):
        return project_private_fixture(data, {"video": evidence})["sources"]["video"]

    def test_one_buyer_hidden_even_with_ten_visits(self):
        r = self.row(sample(buyers=1, refunds=1), {"gross_confirmed_kopecks": 1})
        self.assertEqual(r["observed_users"], 10)
        self.assertIsNone(r["buyers"])
        self.assertIsNone(r["gross_confirmed_kopecks"])

    def test_refund_subgroup_independent(self):
        r = self.row(sample(refunds=1), {"gross_confirmed_kopecks": 5,
                      "observed_refund_kopecks": 1, "net_after_observed_refunds_kopecks": 5})
        self.assertIsNone(r["gross_confirmed_kopecks"])
        self.assertIsNone(r["observed_refund_kopecks"])
        self.assertIsNone(r["net_after_observed_refunds_kopecks"])

    def test_independently_supported_net(self):
        r = self.row(sample(), {"gross_confirmed_kopecks": 5,
                      "observed_refund_kopecks": 5, "net_after_observed_refunds_kopecks": 5})
        self.assertIsNone(r["net_after_observed_refunds_kopecks"])

    def test_no_total_or_support_metadata(self):
        r = project_private_fixture(sample(), {"video": {"gross_confirmed_kopecks": 5}})
        self.assertNotIn("totals", r)
        self.assertNotIn("support", r)
        self.assertNotIn("fixture-", repr(r))
        self.assertFalse(r["cross_source_totals_released"])
        self.assertFalse(r["profit_available"])

    def test_sparse_cohort_hidden(self):
        r = self.row(sample(users=4, buyers=4, refunds=4), {})
        self.assertTrue(all(v is None for v in r.values()))

    def test_complementary_buyer_group_hidden(self):
        r = self.row(sample(users=6, buyers=5, refunds=0), {})
        self.assertEqual(r["observed_users"], 6)
        self.assertIsNone(r["buyers"])

    def test_missing_support_not_zero(self):
        r = self.row(sample(), {})
        self.assertTrue(all(r[f] is None for f in MONEY_FIELDS))

    def test_derived_costs_and_contribution_hidden(self):
        r = self.row(sample(), {"observed_generation_kopecks": 10,
                    "observed_expenses_kopecks": 10,
                    "provisional_cash_contribution_kopecks": 10})
        self.assertIsNone(r["observed_generation_kopecks"])
        self.assertIsNone(r["observed_expenses_kopecks"])
        self.assertIsNone(r["provisional_cash_contribution_kopecks"])

    def test_reject_invalid_independent_counts(self):
        for evidence in ({"gross_confirmed_kopecks": 6}, {"observed_generation_kopecks": 11},
                         {"observed_refund_kopecks": True}, {"unknown": 5},
                         {"observed_refund_kopecks": -1}):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                self.row(sample(), evidence)

    def test_reject_unknown_source(self):
        with self.assertRaises(ValueError):
            project_private_fixture(sample(), {"unknown": {}})

    def test_invalid_report_rejected_before_projection(self):
        d = sample()
        d["totals"]["buyers"] += 1
        with self.assertRaises(ValueError):
            self.row(d, {})


    def test_live_disclosure_gates_are_explicitly_closed(self):
        result = project_private_fixture(sample(), {"video": {
            "gross_confirmed_kopecks": 5,
            "observed_refund_kopecks": 5,
            "net_after_observed_refunds_kopecks": 5,
            "observed_generation_kopecks": 10,
        }})
        self.assertFalse(result["dominance_checked"])
        self.assertFalse(result["repeated_release_checked"])
        self.assertTrue(all(value is None for source in result["sources"].values()
                            for field, value in source.items()
                            if field.endswith("_kopecks")))
        self.assertFalse(result["live_release_allowed"])
        self.assertEqual(result["release_scope"], "single_fixed_synthetic_snapshot")


class SyntheticReleaseLedgerTests(unittest.TestCase):
    def test_first_release_allowed_then_exact_repeat_blocked(self):
        from seo_conversion_privacy_fixture import SyntheticReleaseLedger
        ledger = SyntheticReleaseLedger()
        members = {"fixture-a", "fixture-b", "fixture-c", "fixture-d", "fixture-e"}
        self.assertTrue(ledger.authorize("fixture-release-1", members))
        self.assertFalse(ledger.authorize("fixture-release-1", members))

    def test_overlapping_subset_and_superset_blocked(self):
        from seo_conversion_privacy_fixture import SyntheticReleaseLedger
        ledger = SyntheticReleaseLedger()
        members = {"fixture-a", "fixture-b", "fixture-c", "fixture-d", "fixture-e"}
        self.assertTrue(ledger.authorize("fixture-release-1", members))
        self.assertFalse(ledger.authorize("fixture-release-2", {"fixture-a", "fixture-b", "fixture-c", "fixture-d", "fixture-e"}))
        self.assertFalse(ledger.authorize("fixture-release-3", {"fixture-a", "fixture-b", "fixture-c", "fixture-d", "fixture-e", "fixture-f"}))
        self.assertFalse(ledger.authorize("fixture-release-4", {"fixture-a", "fixture-b", "fixture-c", "fixture-d", "fixture-e"}))

    def test_disjoint_cohort_allowed(self):
        from seo_conversion_privacy_fixture import SyntheticReleaseLedger
        ledger = SyntheticReleaseLedger()
        self.assertTrue(ledger.authorize("fixture-release-1", {f"fixture-a{i}" for i in range(5)}))
        self.assertTrue(ledger.authorize("fixture-release-2", {f"fixture-b{i}" for i in range(5)}))

    def test_reject_real_identifiers_and_empty_sets(self):
        from seo_conversion_privacy_fixture import SyntheticReleaseLedger
        ledger = SyntheticReleaseLedger()
        with self.assertRaises(ValueError):
            ledger.authorize("live-release", {"fixture-a"})
        with self.assertRaises(ValueError):
            ledger.authorize("fixture-release", {"customer-123"})
        with self.assertRaises(ValueError):
            ledger.authorize("fixture-empty", set())



class DominanceDiagnosticTests(unittest.TestCase):
    def test_balanced_five_contributors_not_dominant(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {f"fixture-user-{i}": 2000 for i in range(5)}
        self.assertFalse(is_dominant_fixture_cell(amounts))

    def test_one_contributor_over_half_is_dominant(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {"fixture-user-0": 6000, **{
            f"fixture-user-{i}": 1000 for i in range(1, 5)
        }}
        self.assertTrue(is_dominant_fixture_cell(amounts))

    def test_top_two_contributors_over_eighty_percent_are_dominant(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {
            "fixture-user-0": 4100, "fixture-user-1": 4100,
            "fixture-user-2": 600, "fixture-user-3": 600,
            "fixture-user-4": 600,
        }
        self.assertTrue(is_dominant_fixture_cell(amounts))

    def test_exact_thresholds_are_not_over_threshold(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {
            "fixture-user-0": 5000, "fixture-user-1": 3000,
            "fixture-user-2": 1000, "fixture-user-3": 500,
            "fixture-user-4": 500,
        }
        self.assertFalse(is_dominant_fixture_cell(amounts))

    def test_fewer_than_five_positive_contributors_is_suppressed(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {"fixture-user-0": 100, "fixture-user-1": 100,
                   "fixture-user-2": 100, "fixture-user-3": 100,
                   "fixture-user-4": 0}
        self.assertTrue(is_dominant_fixture_cell(amounts))

    def test_invalid_inputs_rejected(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        for amounts in ({"customer-1": 100, **{
                            f"fixture-user-{i}": 100 for i in range(4)}},
                        {f"fixture-user-{i}": -1 for i in range(5)},
                        {f"fixture-user-{i}": True for i in range(5)}):
            with self.subTest(amounts=amounts), self.assertRaises(ValueError):
                is_dominant_fixture_cell(amounts)
        with self.assertRaises(ValueError):
            is_dominant_fixture_cell({f"fixture-user-{i}": 1 for i in range(5)},
                                     max_single_share_bps=8000,
                                     max_top_two_share_bps=7000)



    def test_top_three_contributors_over_ninety_percent_are_dominant(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {
            "fixture-user-0": 3100, "fixture-user-1": 3100,
            "fixture-user-2": 3100, "fixture-user-3": 400,
            "fixture-user-4": 300,
        }
        self.assertTrue(is_dominant_fixture_cell(amounts))

    def test_invalid_top_three_threshold_order_rejected(self):
        from seo_conversion_privacy_fixture import is_dominant_fixture_cell
        amounts = {f"fixture-user-{i}": 1000 for i in range(5)}
        with self.assertRaises(ValueError):
            is_dominant_fixture_cell(amounts, max_top_two_share_bps=8000,
                                     max_top_three_share_bps=7000)
