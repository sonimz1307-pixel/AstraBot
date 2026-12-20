import ast
import os
import unittest
from pathlib import Path
from unittest.mock import patch


class RewardModes(unittest.TestCase):
    def test_payout_disabled_before_database(self):
        root = Path(__file__).resolve().parents[1]
        scope = {"os": os, "PartnerProgramError": ValueError}
        for path in ["app/services/partner_program.py", "main.py"]:
            tree = ast.parse((root / path).read_text())
            tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                         and n.name in ("partner_rewards_mode", "create_partner_payout",
                                        "_tg_partner_balance_for")]
            exec(compile("from __future__ import annotations\n" + ast.unparse(tree),
                         path, "exec"), scope)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(scope["partner_rewards_mode"](), "rub")
            for mode in ("tokens", "unknown", ""):
                os.environ["PARTNER_REWARDS_MODE"] = mode
                self.assertEqual(scope["_tg_partner_balance_for"](1),
                                 {"mode": "tokens" if mode == "tokens" else "review",
                                  "status": "review"})
                with self.assertRaisesRegex(ValueError, "Вывод на карту отключён"):
                    scope["create_partner_payout"](partner_user_id=1, amount_rub=1000,
                                                   card_number="", card_holder_name="")

    def test_token_and_review_modes_do_not_create_cash_balance_rows(self):
        tree = ast.parse(Path("app/services/partner_program.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == "ensure_partner_profile")
        parents = {child: parent for parent in ast.walk(fn) for child in ast.iter_child_nodes(parent)}
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "_ensure_partner_balance"]
        self.assertEqual(len(calls), 3)
        for call in calls:
            expression = parents[call]
            guard = parents[expression]
            self.assertIsInstance(expression, ast.Expr)
            self.assertIsInstance(guard, ast.If)
            self.assertIn(expression, guard.body)
            self.assertEqual(ast.unparse(guard.test), "partner_rewards_mode() == 'rub'")

    def test_only_verified_telegram_reads_summary(self):
        tree = ast.parse(Path("main.py").read_text())
        tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef)
                     and f.name == "_tg_partner_balance_for"]
        seen = []
        def summary(db, channel, uid):
            seen.append((channel, uid))
            return {"status": "ready", "earned_tokens": 21, "credited_tokens": 21, "carry_tenths": 0}
        scope = dict(sb=object(), partner_rewards_mode=lambda: "tokens", partner_token_summary=summary)
        exec(compile("from __future__ import annotations\n" + ast.unparse(tree), "main", "exec"), scope)
        lookup = scope["_tg_partner_balance_for"]
        self.assertEqual(lookup(81), {"mode": "tokens", "status": "review"})
        self.assertEqual(seen, [])
        self.assertEqual(lookup(81, verified=True)["credited_tokens"], 21)
        self.assertEqual(seen, [("telegram", 81)])
