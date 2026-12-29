import base64
import hashlib
import json
import unittest
from unittest.mock import patch

from analytics.financial_manifest_authenticity import (
    FinancialManifestVerificationError,
    load_trusted_financial_manifest_public_keys,
    verify_signed_financial_manifest,
)


class FinancialManifestAuthenticityTests(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.keys = {"provider-key-2026": base64.b64encode(public).decode("ascii")}
        self.content = b"entry_id,amount,currency\ncost-1,1.25,USD\n"
        self.manifest = {
            "manifest_id": "provider-export-2026-12-001",
            "version": 1,
            "source_kind": "provider_cost",
            "source_system": "kie-billing-export",
            "source_account_id": "account-main",
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
            "issued_at": "2026-12-19T02:00:00Z",
            "signing_key_id": "provider-key-2026",
            "documents": [{
                "source_document": "invoice-dec.csv",
                "content_sha256": hashlib.sha256(self.content).hexdigest(),
                "entry_count": 1,
                "totals_by_currency": {"USD": "1.25"},
            }],
        }
        self.sign()

    def sign(self):
        payload = json.dumps(
            self.manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        self.manifest["signature"] = base64.b64encode(
            self.private.sign(payload)
        ).decode("ascii")

    def verify(self, **overrides):
        args = {
            "document_contents": {"invoice-dec.csv": self.content},
            "trusted_public_keys": self.keys,
            "expected_source_kind": "provider_cost",
            "expected_source_system": "kie-billing-export",
            "expected_account_id": "account-main",
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
        }
        args.update(overrides)
        return verify_signed_financial_manifest(self.manifest, **args)

    def test_valid_signature_and_exact_document_hash_produce_verified_controls(self):
        result = self.verify()
        self.assertTrue(result["signature_verified"])
        self.assertTrue(result["documents"][0]["manifest_signature_verified"])
        self.assertEqual(result["documents"][0]["manifest_reference"], self.manifest["manifest_id"])

    def test_tampered_manifest_is_rejected(self):
        self.manifest["source_account_id"] = "other-account"
        with self.assertRaisesRegex(FinancialManifestVerificationError, "signature"):
            self.verify()

    def test_tampered_document_bytes_are_rejected(self):
        with self.assertRaisesRegex(FinancialManifestVerificationError, "hash mismatch"):
            self.verify(document_contents={"invoice-dec.csv": self.content + b"tampered"})

    def test_untrusted_signer_is_rejected(self):
        with self.assertRaisesRegex(FinancialManifestVerificationError, "trusted key"):
            self.verify(trusted_public_keys={})

    def test_wrong_expected_account_or_period_is_rejected(self):
        with self.assertRaisesRegex(FinancialManifestVerificationError, "does not match expected scope"):
            self.verify(expected_account_id="different-account")
        with self.assertRaisesRegex(FinancialManifestVerificationError, "period"):
            self.verify(period_start="2026-11-01")

    def test_missing_or_extra_documents_are_rejected(self):
        with self.assertRaisesRegex(FinancialManifestVerificationError, "exactly match"):
            self.verify(document_contents={})
        with self.assertRaisesRegex(FinancialManifestVerificationError, "exactly match"):
            self.verify(document_contents={
                "invoice-dec.csv": self.content, "unexpected.csv": b"data"
            })

    def test_invalid_signature_is_rejected(self):
        self.manifest["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
        with self.assertRaisesRegex(FinancialManifestVerificationError, "signature is invalid"):
            self.verify()


    def test_operator_key_registry_loads_canonical_public_keys(self):
        raw = json.dumps(self.keys)
        loaded = load_trusted_financial_manifest_public_keys({
            "NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": raw,
        })
        self.assertEqual(loaded, self.keys)

    def test_operator_key_registry_rejects_duplicate_key_ids(self):
        encoded = next(iter(self.keys.values()))
        raw = '{"provider-key-2026":"' + encoded + '","provider-key-2026":"' + encoded + '"}'
        with self.assertRaisesRegex(FinancialManifestVerificationError, "duplicate"):
            load_trusted_financial_manifest_public_keys({
                "NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": raw,
            })

    def test_operator_key_registry_rejects_invalid_key_length(self):
        raw = json.dumps({"provider-key-2026": base64.b64encode(b"short").decode("ascii")})
        with self.assertRaisesRegex(FinancialManifestVerificationError, "32 bytes"):
            load_trusted_financial_manifest_public_keys({
                "NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": raw,
            })

    def test_operator_key_registry_fails_closed_when_unconfigured(self):
        with self.assertRaisesRegex(FinancialManifestVerificationError, "not configured"):
            load_trusted_financial_manifest_public_keys({})


if __name__ == "__main__":
    unittest.main()
