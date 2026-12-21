import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def function_source(path: Path, function_name: str) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        item for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == function_name
    )
    return ast.get_source_segment(source, node)


class YooKassaPartnerTopupTypeContract(unittest.TestCase):
    def test_only_standalone_topups_are_enqueued_for_partner_rewards(self):
        source = function_source(ROOT / "main.py", "_yookassa_post_apply_side_effects")
        self.assertIn('if payment_type == "topup" and not plan_code:', source)
        enqueue = source.index("await _enqueue_partner_topup_event(")
        guard = source.rindex('if payment_type == "topup" and not plan_code:', 0, enqueue)
        self.assertLess(guard, enqueue)

    def test_subscription_notification_remains_separate_from_partner_reward(self):
        source = function_source(ROOT / "main.py", "_yookassa_post_apply_side_effects")
        self.assertIn('if payment_type == "subscription":', source)
        self.assertIn("plan_code", source)


if __name__ == "__main__":
    unittest.main()
