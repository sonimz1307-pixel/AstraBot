import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def function_source(path: str, function_name: str) -> str:
    source = (ROOT / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        item for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == function_name
    )
    return ast.get_source_segment(source, node)


class PartnerTopupAttributionGuardTests(unittest.TestCase):
    def test_tbank_subscription_orders_never_enter_partner_topup_route(self):
        source = function_source("app/services/tbank_payments.py", "route_partner_delivery")
        self.assertIn('if order.get("plan_code"):', source)
        self.assertIn('"skipped": "subscription"', source)
        self.assertIn('"payment_provider": "tbank"', source)

    def test_yookassa_partner_event_is_limited_to_standalone_topups(self):
        source = function_source("main.py", "_yookassa_post_apply_side_effects")
        condition = 'if payment_type == "topup" and not plan_code and partner_rewards_mode() == "rub":'
        self.assertIn(condition, source)
        enqueue = source.index("await _enqueue_partner_topup_event(")
        guard = source.rindex(condition, 0, enqueue)
        self.assertLess(guard, enqueue)
    def test_candidate_schema_limits_rewards_to_topups(self):
        sql = (ROOT / "scripts/partner_token_purchase_events.sql").read_text(encoding="utf-8")
        self.assertIn("CHECK (purchase_type = 'topup')", sql)


if __name__ == "__main__":
    unittest.main()
