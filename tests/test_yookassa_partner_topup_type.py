import ast
import unittest
from unittest.mock import AsyncMock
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


class YooKassaPartnerTopupTypeContract(unittest.IsolatedAsyncioTestCase):
    async def test_only_standalone_topups_are_enqueued_for_partner_rewards(self):
        # Isolate the handler from application startup and external clients.
        name = "_yookassa_post_apply_side_effects"
        source = function_source(ROOT / "main.py", name)
        enqueue = AsyncMock()
        scope = {"_enqueue_partner_topup_event": enqueue, "partner_rewards_mode": lambda: "rub"}
        exec("from __future__ import annotations\n" + source, scope)
        for kind, plan, eligible in [
            ("topup", None, True),
            ("topup", "pro", False),
            ("subscription", "pro", False),
            ("subscription", None, False),
            ("unknown", None, False),
        ]:
            with self.subTest(kind=kind, plan=plan):
                enqueue.reset_mock()
                await scope[name]({
                    "user_id": 42, "payment_id": "pay-1", "tokens": 5,
                    "amount_rub": 65, "payment_type": kind, "plan_code": plan,
                    "newly_applied": False,
                }, event="periodic.reconcile")
                if eligible:
                    enqueue.assert_awaited_once_with(
                        user_id=42, payment_id="pay-1", tokens=5, amount_rub=65,
                        provider="yookassa", meta={"event": "periodic.reconcile",
                        "status": "succeeded", "payment_type": "topup"},
                    )
                else:
                    enqueue.assert_not_called()
        for mode in ("tokens", "review"):
            with self.subTest(mode=mode):
                enqueue.reset_mock()
                scope["partner_rewards_mode"] = lambda: mode
                await scope[name]({
                    "user_id": 42, "payment_id": "pay-1", "tokens": 5,
                    "amount_rub": 65, "payment_type": "topup",
                    "newly_applied": False,
                }, event="periodic.reconcile")
                enqueue.assert_not_called()

    def test_subscription_notification_remains_separate_from_partner_reward(self):
        source = function_source(ROOT / "main.py", "_yookassa_post_apply_side_effects")
        self.assertIn('if payment_type == "subscription":', source)
        self.assertIn("plan_code", source)


if __name__ == "__main__":
    unittest.main()
