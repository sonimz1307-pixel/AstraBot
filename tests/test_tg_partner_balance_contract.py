import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "main.py"
SOURCE = MAIN.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def function_source(name):
    node = next(
        item for item in TREE.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == name
    )
    return ast.get_source_segment(SOURCE, node)


class TelegramPartnerBalanceApiContractTests(unittest.TestCase):
    def test_token_balance_requires_verified_telegram_identity(self):
        source = function_source("_tg_partner_balance_for")
        self.assertIn('if mode == "tokens" and verified and user_id > 0:', source)
        self.assertIn('partner_token_summary(sb, "telegram", user_id)', source)
        self.assertIn('{"mode": mode, "status": "review"}', source)

    def test_account_endpoint_returns_partner_balance_for_verified_user(self):
        source = function_source("tg_account_info")
        self.assertIn('verified_tg_identity = user_id > 0', source)
        self.assertIn('_tg_partner_balance_for(user_id, verified=verified_tg_identity)', source)
        self.assertIn('"partner_balance": partner_balance', source)

    def test_unverified_fallback_identity_does_not_unlock_token_summary(self):
        source = function_source("tg_account_info")
        self.assertIn("# Fallback for testing in browser and for old Telegram clients.", source)
        self.assertIn("partner_balance = _tg_partner_balance_for(user_id, verified=verified_tg_identity)", source)
        self.assertIn("verified_tg_identity = user_id > 0", source)
        self.assertLess(
            source.index("verified_tg_identity = user_id > 0"),
            source.index("# Fallback for testing in browser and for old Telegram clients."),
        )


if __name__ == "__main__":
    unittest.main()
