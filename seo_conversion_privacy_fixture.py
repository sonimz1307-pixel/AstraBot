"""Conservative synthetic-only disclosure policy.

This is not a live authorizer or proof of anonymity. Support counts must be
independently verified by an eventual trusted producer, not inferred from
visits. No cross-source totals, arbitrary time queries or raw support counts.
"""
from seo_conversion_report_fixture import project_fixture_report

K = 5
COST_FIELDS = (
    "observed_generation_kopecks", "observed_payment_fee_kopecks",
    "observed_partner_reward_kopecks", "observed_other_direct_kopecks",
)
MONEY_FIELDS = ("gross_confirmed_kopecks", "observed_refund_kopecks",
                *COST_FIELDS, "net_after_observed_refunds_kopecks",
                "observed_expenses_kopecks", "provisional_cash_contribution_kopecks")


def project_private_fixture(raw, support):
    """Fixed snapshot only. Null means suppressed or unavailable, never zero.

    Support counts are synthetic evidence for distinct contributors to each
    amount, not purchase/refund event counts. Never return them. Live
    completeness, dominance and repeated-release review remain required.
    """
    report = project_fixture_report(raw)
    if not isinstance(support, dict) or set(support) - set(report["sources"]):
        raise ValueError("invalid support source")
    rows = {}
    for source, row in report["sources"].items():
        evidence = support.get(source, {})
        if not isinstance(evidence, dict) or set(evidence) - set(MONEY_FIELDS):
            raise ValueError("invalid support fields")
        users, buyers = row["observed_users"], row["buyers"]
        for field, n in evidence.items():
            limit = buyers if field in ("gross_confirmed_kopecks", "observed_refund_kopecks",
                                        "observed_payment_fee_kopecks", "observed_partner_reward_kopecks",
                                        "net_after_observed_refunds_kopecks") else users
            if type(n) is not int or not 0 <= n <= limit:
                raise ValueError("invalid independent contributor count")
        out = {field: None for field in MONEY_FIELDS}
        out["observed_users"] = users if users >= K else None
        # Do not expose a small complementary group by subtraction.
        out["buyers"] = buyers if buyers >= K and users-buyers >= K else None
        for field in ("gross_confirmed_kopecks", "observed_refund_kopecks", *COST_FIELDS):
            if users >= K and field in row and evidence.get(field, 0) >= K:
                out[field] = row[field]
        # Never disclose a derived metric that reconstructs a hidden component.
        dependencies = {
            "net_after_observed_refunds_kopecks": ("gross_confirmed_kopecks", "observed_refund_kopecks"),
            "observed_expenses_kopecks": COST_FIELDS,
            "provisional_cash_contribution_kopecks": ("net_after_observed_refunds_kopecks", "observed_expenses_kopecks"),
        }
        for field, parts in dependencies.items():
            if field in row and evidence.get(field, 0) >= K and all(out[p] is not None for p in parts):
                out[field] = row[field]
        rows[source] = out
    return {"kind": "synthetic_seo_privacy_preview", "synthetic": True,
            "observed_from": report["observed_from"], "as_of": report["as_of"],
            "sources": rows, "minimum_contributors": K,
            "cross_source_totals_released": False, "coverage_verified": False,
            "profit_available": False,
            "dominance_checked": False,
            "repeated_release_checked": False,
            "live_release_allowed": False,
            "release_scope": "single_fixed_synthetic_snapshot"}


class SyntheticReleaseLedger:
    """Process-local test double; NOT durable, distributed, or production safe.

    Reject any second release whose contributor set overlaps a prior release.
    This conservative rule prevents differencing in fixture tests, but a live
    deployment needs an atomic durable ledger and a reviewed privacy policy.
    """
    def __init__(self):
        self._released = {}

    def authorize(self, release_id, contributor_ids):
        if not isinstance(release_id, str) or not release_id.startswith("fixture-"):
            raise ValueError("fixture release id required")
        if not isinstance(contributor_ids, (set, frozenset)) or not contributor_ids:
            raise ValueError("non-empty fixture contributor set required")
        if any(not isinstance(x, str) or not x.startswith("fixture-") for x in contributor_ids):
            raise ValueError("fixture contributor ids required")
        if release_id in self._released:
            return False
        if any(contributor_ids & prior for prior in self._released.values()):
            return False
        self._released[release_id] = frozenset(contributor_ids)
        return True



def is_dominant_fixture_cell(contributor_amounts, *, max_single_share_bps=5000,
                            max_top_two_share_bps=8000, max_top_three_share_bps=9000):
    """Diagnostic for synthetic fixtures only; never authorizes report release.

    Amounts must be independently supplied per-contributor integer kopecks.
    The provisional 50% / 80% thresholds are test parameters, not an approved
    live disclosure policy. A live policy needs privacy-owner approval and
    validation against the actual distribution before any reporting.
    """
    if not isinstance(contributor_amounts, dict):
        raise ValueError("contributor amounts must be a mapping")
    if type(max_single_share_bps) is not int or not 1 <= max_single_share_bps <= 10000:
        raise ValueError("invalid single-contributor threshold")
    if type(max_top_two_share_bps) is not int or not 1 <= max_top_two_share_bps <= 10000:
        raise ValueError("invalid top-two threshold")
    if type(max_top_three_share_bps) is not int or not 1 <= max_top_three_share_bps <= 10000:
        raise ValueError("invalid top-three threshold")
    if max_top_two_share_bps < max_single_share_bps:
        raise ValueError("top-two threshold cannot be lower than single threshold")
    if max_top_three_share_bps < max_top_two_share_bps:
        raise ValueError("top-three threshold cannot be lower than top-two threshold")
    if any(not isinstance(key, str) or not key.startswith("fixture-")
           for key in contributor_amounts):
        raise ValueError("fixture contributor ids required")
    values = list(contributor_amounts.values())
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("contributor amounts must be non-negative integer kopecks")
    positive = [value for value in values if value > 0]
    if len(positive) < K:
        return True
    total = sum(positive)
    if total <= 0:
        return True
    positive.sort(reverse=True)
    # Integer arithmetic avoids floating-point disclosure-boundary drift.
    return (positive[0] * 10000 > total * max_single_share_bps
            or sum(positive[:2]) * 10000 > total * max_top_two_share_bps
            or sum(positive[:3]) * 10000 > total * max_top_three_share_bps)
