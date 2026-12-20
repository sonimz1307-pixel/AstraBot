import ast
import unittest
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def topup_packs():
    tree = ast.parse((ROOT / "main.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "TOPUP_PACKS" for t in n.targets))
    return ast.literal_eval(node.value)


class PartnerTokenEconomics(unittest.TestCase):
    def test_workspace_and_telegram_catalogues_match(self):
        packs = topup_packs()
        html = (ROOT / "web_workspace_frontend/tariffs.html").read_text()
        expected = [(5,65),(20,210),(60,580),(100,940),(200,1800)]
        self.assertEqual([(p["tokens"],p["rub"]) for p in packs], expected)
        for tokens, rub in expected:
            self.assertIn(f'data-tokens="{tokens}"', html)
            self.assertIn(f'<div class="price">{rub} ₽</div>', html)
            self.assertIn(f'{tokens} токенов', html)

    def test_historical_wholesale_cost_and_reward_saving_range(self):
        cost_per_token = Decimal("115880") / Decimal("275000")
        packs = topup_packs()
        savings = []
        for pack in packs:
            cash_commission = Decimal(pack["rub"]) * Decimal("0.10")
            token_reward_cost = (Decimal(pack["tokens"]) * Decimal("0.10")) * cost_per_token
            savings.append((cash_commission-token_reward_cost)/cash_commission*100)
        self.assertGreater(min(savings), Decimal("95.3"))
        self.assertLess(max(savings), Decimal("96.8"))

    def test_economics_document_uses_customer_package_rate_not_wholesale_ratio(self):
        doc = (ROOT / "docs/partner-token-reward-economics.md").read_text()
        self.assertIn("0.07692", doc)
        self.assertIn("0.11111", doc)
        self.assertIn("95.32%", doc)
        self.assertIn("96.76%", doc)
        self.assertIn("wholesale/acquisition cost ratio", doc)


if __name__ == "__main__":
    unittest.main()
