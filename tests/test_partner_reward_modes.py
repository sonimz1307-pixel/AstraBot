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
