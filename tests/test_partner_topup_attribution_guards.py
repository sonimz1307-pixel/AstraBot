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
        self.assertIn('if payment_type == "topup" and not plan_code:', source)
        enqueue = source.index("await _enqueue_partner_topup_event(")
        guard = source.rindex('if payment_type == "topup" and not plan_code:', 0, enqueue)
        self.assertLess(guard, enqueue)

    def test_admin_stars_credit_is_not_attributed_to_partner(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        admin_start = source.index('if payload.startswith("admin_stars_200"):')
        normal_stars_start = source.index('if not payload.startswith("stars_topup:")', admin_start)
        admin_block = source[admin_start:normal_stars_start]
        self.assertIn("ADMIN_STARS_200_REASON", admin_block)
        self.assertNotIn("_enqueue_partner_topup_event(", admin_block)
        self.assertIn('"admin_only": True', admin_block)

    def test_stars_are_not_silently_accepted_by_token_reward_sql(self):
        sql = (ROOT / "scripts/partner_token_purchase_events.sql").read_text(encoding="utf-8")
        self.assertIn("CHECK (provider IN ('tbank','yookassa'))", sql)
        self.assertIn("CHECK (purchase_type = 'topup')", sql)
        self.assertNotIn("'telegram_stars'", sql)

    def test_token_consumer_fails_closed_for_unverified_provider(self):
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        self.assertIn('provider not in {"tbank", "yookassa"}', source)
        self.assertIn('raise RuntimeError("Partner token provider requires review")', source)


if __name__ == "__main__":
    unittest.main()
