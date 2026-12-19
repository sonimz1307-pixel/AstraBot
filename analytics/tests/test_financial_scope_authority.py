import base64
import json
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from analytics.financial_scope_authority import (
    FinancialScopeAuthorityVerificationError,
    load_trusted_financial_scope_authority_public_keys,
    verify_financial_scope_authority_attestation,
)


class FinancialScopeAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.keys = {"operator-authority-2026": base64.b64encode(public).decode("ascii")}
        self.attestation = {
            "attestation_id": "scope-kie-main-2026-12",
            "version": 1,
            "authority_key_id": "operator-authority-2026",
            "subject_signing_key_id": "kie-export-key",
            "manifest_id": "kie-manifest-2026-12",
            "source_kind": "provider_cost",
            "source_system": "kie-billing-export",
            "source_account_id": "kie-account-main",
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
            "enumeration_method": "provider_account_period_export",
            "enumeration_reference": "operator-reviewed:kie-export-v1",
            "complete_export": True,
            "issued_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-01-31T00:00:00Z",
        }
        self.sign()

    def sign(self):
        payload = json.dumps(
            self.attestation, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        self.attestation["signature"] = base64.b64encode(
            self.private.sign(payload)
        ).decode("ascii")

    def verify(self, **overrides):
        args = {
            "trusted_public_keys": self.keys,
            "expected_manifest_id": "kie-manifest-2026-12",
            "expected_signing_key_id": "kie-export-key",
            "expected_source_kind": "provider_cost",
            "expected_source_system": "kie-billing-export",
            "expected_account_id": "kie-account-main",
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
            "as_of": "2026-12-19T12:00:00Z",
        }
        args.update(overrides)
        return verify_financial_scope_authority_attestation(self.attestation, **args)

    def test_operator_signed_complete_scope_is_verified(self):
        result = self.verify()
        self.assertTrue(result["verified"])
        self.assertEqual(result["attestation_id"], "scope-kie-main-2026-12")

    def test_caller_cannot_rebind_attestation_to_another_manifest_or_account(self):
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "manifest_id"):
            self.verify(expected_manifest_id="different-manifest")
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "source_account_id"):
            self.verify(expected_account_id="other-account")

    def test_incomplete_export_claim_is_rejected(self):
        self.attestation["complete_export"] = False
        self.sign()
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "complete account-period"):
            self.verify()

    def test_expired_attestation_is_rejected(self):
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "not currently valid"):
            self.verify(as_of="2027-02-01T00:00:00Z")

    def test_untrusted_operator_key_is_rejected(self):
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "not in the operator trust"):
            self.verify(trusted_public_keys={})

    def test_tampered_attestation_is_rejected(self):
        self.attestation["enumeration_reference"] = "unreviewed"
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "signature is invalid"):
            self.verify()

    def test_authority_registry_fails_closed_when_missing(self):
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "not configured"):
            load_trusted_financial_scope_authority_public_keys({})

    def test_authority_registry_rejects_duplicate_ids(self):
        encoded = next(iter(self.keys.values()))
        raw = '{"operator-authority-2026":"' + encoded + '","operator-authority-2026":"' + encoded + '"}'
        with self.assertRaisesRegex(FinancialScopeAuthorityVerificationError, "duplicate"):
            load_trusted_financial_scope_authority_public_keys({
                "NABEX_FINANCIAL_SCOPE_AUTHORITY_PUBLIC_KEYS_JSON": raw,
            })


if __name__ == "__main__":
    unittest.main()
