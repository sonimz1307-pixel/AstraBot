import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PartnerTokenProviderAllowlistContract(unittest.TestCase):
    def test_token_consumer_only_accepts_providers_with_verified_evidence_adapters(self):
        source = (ROOT / "worker_chat.py").read_text(encoding="utf-8")
        self.assertIn('provider not in {"tbank", "yookassa"}', source)
        self.assertIn('raise RuntimeError("Partner token provider requires review")', source)
    def test_candidate_schema_matches_supported_payment_providers(self):
        sql = (ROOT / "scripts/partner_token_purchase_events.sql").read_text(encoding="utf-8")
        self.assertIn("CHECK (provider IN ('tbank','yookassa'))", sql)


if __name__ == "__main__":
    unittest.main()
