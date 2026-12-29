import base64
import hashlib
import json
import unittest

from analytics.authenticated_financial_source_coverage import (
    verify_authenticated_financial_source_coverage,
)


class AuthenticatedFinancialSourceCoverageTests(unittest.TestCase):
    def test_complete_signed_manifest_is_not_release_eligible_without_scope_authority(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        content = b"entry_id,amount,currency\ncost-1,1.25,USD\n"
        manifest = {
            "manifest_id": "invoice-bundle-2026-12",
            "version": 1,
            "source_kind": "provider_cost",
            "source_system": "kie-billing-export",
            "source_account_id": "account-main",
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
            "issued_at": "2026-12-19T02:00:00Z",
            "signing_key_id": "trusted-key",
            "documents": [{
                "source_document": "invoice.csv",
                "content_sha256": hashlib.sha256(content).hexdigest(),
                "entry_count": 1,
                "totals_by_currency": {"USD": "1.25"},
            }],
        }
        payload = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        manifest["signature"] = base64.b64encode(private.sign(payload)).decode("ascii")
        result = verify_authenticated_financial_source_coverage(
            [{
                "entry_id": "cost-1", "source_document": "invoice.csv",
                "incurred_at": "2026-12-10", "currency": "USD", "amount": "1.25",
            }],
            manifest=manifest,
            document_contents={"invoice.csv": content},
            trusted_public_keys={"trusted-key": base64.b64encode(public).decode("ascii")},
            source_kind="provider_cost",
            source_system="kie-billing-export",
            account_id="account-main",
            period_start="2026-12-01",
            period_end="2027-01-01",
        )
        self.assertTrue(result["manifest_authenticity_verified"])
        self.assertTrue(result["is_complete"])
        self.assertFalse(result["release_eligible"])
        self.assertFalse(result["source_scope_authority_verified"])
        self.assertIn("authoritative source enumeration", result["release_block_reason"])

    def test_valid_signature_but_missing_rows_is_not_release_eligible(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        content = b"entry_id,amount,currency\ncost-1,1.25,USD\n"
        manifest = {
            "manifest_id": "invoice-bundle-2026-12", "version": 1,
            "source_kind": "provider_cost", "source_system": "kie-billing-export",
            "source_account_id": "account-main", "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01", "issued_at": "2026-12-19T02:00:00Z",
            "signing_key_id": "trusted-key",
            "documents": [{
                "source_document": "invoice.csv",
                "content_sha256": hashlib.sha256(content).hexdigest(),
                "entry_count": 1, "totals_by_currency": {"USD": "1.25"},
            }],
        }
        payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        manifest["signature"] = base64.b64encode(private.sign(payload)).decode()
        result = verify_authenticated_financial_source_coverage(
            [], manifest=manifest, document_contents={"invoice.csv": content},
            trusted_public_keys={"trusted-key": base64.b64encode(public).decode()},
            source_kind="provider_cost", source_system="kie-billing-export",
            account_id="account-main", period_start="2026-12-01", period_end="2027-01-01",
        )
        self.assertTrue(result["manifest_authenticity_verified"])
        self.assertFalse(result["is_complete"])
        self.assertFalse(result["release_eligible"])


if __name__ == "__main__":
    unittest.main()
