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


class PartnerTokenProviderAllowlistContract(unittest.TestCase):
    def test_token_consumer_only_accepts_providers_with_verified_evidence_adapters(self):
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        self.assertIn('provider not in {"tbank", "yookassa"}', source)
        self.assertIn('raise RuntimeError("Partner token provider requires review")', source)

    def test_ordinary_stars_topups_are_not_misrepresented_as_supported_token_provider(self):
        source = function_source(ROOT / "main.py", "_enqueue_partner_topup_event")
        self.assertIn('"payment_provider": str(provider or "unknown")', source)
        stars = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('provider="telegram_stars"', stars)
        self.assertIn('ADMIN_STARS_200_REASON = "telegram_stars_admin_200"', stars)
        admin_payment = stars.split('if payload.startswith("admin_stars_200"):', 2)[2]
        admin_payment = admin_payment.split('if not payload.startswith("stars_topup:")', 1)[0]
        self.assertIn("if not _is_admin(user_id):", admin_payment)
        self.assertIn('if int(admin_payload.get("admin_user_id") or 0) != user_id:', admin_payment)

    def test_candidate_token_event_schema_does_not_accept_unverified_stars_provider(self):
        sql = (ROOT / "scripts/partner_token_purchase_events.sql").read_text(encoding="utf-8")
        self.assertIn("CHECK (provider IN ('tbank','yookassa'))", sql)
        self.assertNotIn("'telegram_stars'", sql)


if __name__ == "__main__":
    unittest.main()
