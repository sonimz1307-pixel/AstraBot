import base64
import hashlib
import json
import os
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from analytics.financial_import_pipeline import (
    import_authenticated_payment_fee_csv_to_staging,
    import_authenticated_provider_cost_csv_to_staging,
)
from analytics.financial_manifest_authenticity import verify_signed_financial_manifest


class AuthenticatedFinancialImportPipelineTests(unittest.TestCase):
    def setUp(self):
        self.private = Ed25519PrivateKey.generate()
        public = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.keys = {"trusted-export-key": base64.b64encode(public).decode("ascii")}
        self.registry_patch = patch.dict(os.environ, {
            "NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": json.dumps(self.keys),
        })
        self.registry_patch.start()
        self.addCleanup(self.registry_patch.stop)
        self.conn = Mock()
        self.conn.execute.return_value.fetchone.return_value = (True,)

    def signed_manifest(self, *, content, source_kind, source_system, account_id,
                        document, count, currency, total):
        manifest = {
            "manifest_id": "signed-export-2026-12",
            "version": 1,
            "source_kind": source_kind,
            "source_system": source_system,
            "source_account_id": account_id,
            "period_start": "2026-12-01",
            "period_end_exclusive": "2027-01-01",
            "issued_at": "2026-12-19T02:00:00Z",
            "signing_key_id": "trusted-export-key",
            "documents": [{
                "source_document": document,
                "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "entry_count": count,
                "totals_by_currency": {currency: total},
            }],
        }
        payload = json.dumps(
            manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        manifest["signature"] = base64.b64encode(
            self.private.sign(payload)
        ).decode("ascii")
        return manifest

    def test_persisted_manifest_can_be_reverified_against_immutable_digest(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\\n"
            "cost-1,kie,Seedance 2.5,task-1,1.25,USD,2026-12-10,invoice.csv"
        )
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        manifest = self.signed_manifest(
            content=content, source_kind="provider_cost",
            source_system="kie-billing-export", account_id="kie-account-main",
            document="invoice.csv", count=1, currency="USD", total="1.25",
        )
        result = verify_signed_financial_manifest(
            manifest, document_digests={"invoice.csv": digest},
            trusted_public_keys=self.keys,
            expected_source_kind="provider_cost",
            expected_source_system="kie-billing-export",
            expected_account_id="kie-account-main",
            period_start="2026-12-01",
            period_end_exclusive="2027-01-01",
        )
        self.assertTrue(result["signature_verified"])
        self.assertEqual(result["documents"][0]["content_sha256"], digest)

    def test_signed_provider_cost_import_is_verified_before_persistence(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance 2.5,task-1,1.25,USD,2026-12-10,invoice.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="provider_cost",
            source_system="kie-billing-export", account_id="kie-account-main",
            document="invoice.csv", count=1, currency="USD", total="1.25",
        )
        result = import_authenticated_provider_cost_csv_to_staging(
            self.conn, content=content, source_document="invoice.csv",
            manifest=manifest,
            source_system="kie-billing-export", account_id="kie-account-main",
            period_start="2026-12-01", period_end="2027-01-01",
        )
        self.assertTrue(result["authenticated"])
        self.assertTrue(result["release_eligible"])
        self.assertTrue(result["coverage"]["manifest_authenticity_verified"])
        self.assertEqual(result["inserted_count"], 1)
        self.conn.execute.assert_called_once()
        persisted_payload = json.loads(self.conn.execute.call_args.args[1][4])
        stored_auth = persisted_payload["_nabex_source_authentication"]
        self.assertEqual(stored_auth["manifest"], manifest)
        self.assertEqual(stored_auth["source_account_id"], "kie-account-main")
        self.assertEqual(stored_auth["raw_document_sha256"], manifest["documents"][0]["content_sha256"])
        self.assertTrue(stored_auth["signature_verified_at_import"])
        self.assertTrue(stored_auth["row_coverage_verified_at_import"])

    def test_signed_fee_import_uses_fee_ids_and_currency_controls(self):
        content = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document\n"
            "fee-1,payment-1,main,12.50,RUB,2026-12-10,fees.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="payment_fee",
            source_system="processor-settlement", account_id="shop-main",
            document="fees.csv", count=1, currency="RUB", total="12.50",
        )
        result = import_authenticated_payment_fee_csv_to_staging(
            self.conn, content=content, source_document="fees.csv",
            manifest=manifest,
            source_system="processor-settlement", account_id="shop-main",
            period_start="2026-12-01", period_end="2027-01-01",
        )
        self.assertTrue(result["release_eligible"])
        self.assertEqual(result["inserted_count"], 1)
        self.assertEqual(self.conn.execute.call_args.args[1][3], "fee-1")

    def test_invalid_signature_blocks_database_write(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance,task-1,1.25,USD,2026-12-10,invoice.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="provider_cost",
            source_system="kie-billing-export", account_id="kie-account-main",
            document="invoice.csv", count=1, currency="USD", total="1.25",
        )
        manifest["source_account_id"] = "attacker-account"
        with self.assertRaisesRegex(ValueError, "signature"):
            import_authenticated_provider_cost_csv_to_staging(
                self.conn, content=content, source_document="invoice.csv",
                manifest=manifest,
                source_system="kie-billing-export", account_id="kie-account-main",
                period_start="2026-12-01", period_end="2027-01-01",
            )
        self.conn.execute.assert_not_called()

    def test_signed_control_mismatch_blocks_database_write(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance,task-1,1.25,USD,2026-12-10,invoice.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="provider_cost",
            source_system="kie-billing-export", account_id="kie-account-main",
            document="invoice.csv", count=2, currency="USD", total="2.50",
        )
        with self.assertRaisesRegex(ValueError, "incomplete"):
            import_authenticated_provider_cost_csv_to_staging(
                self.conn, content=content, source_document="invoice.csv",
                manifest=manifest,
                source_system="kie-billing-export", account_id="kie-account-main",
                period_start="2026-12-01", period_end="2027-01-01",
            )
        self.conn.execute.assert_not_called()


    def test_operator_registry_is_used_when_no_keys_are_passed(self):
        content = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document\n"
            "cost-1,kie,Seedance 2.5,task-1,1.25,USD,2026-12-10,invoice.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="provider_cost",
            source_system="kie-billing-export", account_id="kie-account-main",
            document="invoice.csv", count=1, currency="USD", total="1.25",
        )
        with patch.dict(os.environ, {
            "NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON": json.dumps(self.keys),
        }):
            result = import_authenticated_provider_cost_csv_to_staging(
                self.conn, content=content, source_document="invoice.csv",
                manifest=manifest, source_system="kie-billing-export",
                account_id="kie-account-main", period_start="2026-12-01",
                period_end="2027-01-01",
            )
        self.assertTrue(result["authenticated"])
        self.conn.execute.assert_called_once()

    def test_missing_operator_registry_blocks_import_before_database_write(self):
        content = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document\n"
            "fee-1,payment-1,main,12.50,RUB,2026-12-10,fees.csv"
        )
        manifest = self.signed_manifest(
            content=content, source_kind="payment_fee",
            source_system="processor-settlement", account_id="shop-main",
            document="fees.csv", count=1, currency="RUB", total="12.50",
        )
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "not configured"):
                import_authenticated_payment_fee_csv_to_staging(
                    self.conn, content=content, source_document="fees.csv",
                    manifest=manifest, source_system="processor-settlement",
                    account_id="shop-main", period_start="2026-12-01",
                    period_end="2027-01-01",
                )
        self.conn.execute.assert_not_called()


    def test_public_import_entry_points_reject_caller_supplied_trust_registry(self):
        with self.assertRaises(TypeError):
            import_authenticated_provider_cost_csv_to_staging(
                self.conn, content="", source_document="invoice.csv", manifest={},
                trusted_public_keys=self.keys, source_system="kie-billing-export",
                account_id="kie-account-main", period_start="2026-12-01",
                period_end="2027-01-01",
            )
        with self.assertRaises(TypeError):
            import_authenticated_payment_fee_csv_to_staging(
                self.conn, content="", source_document="fees.csv", manifest={},
                trusted_public_keys=self.keys, source_system="processor-settlement",
                account_id="shop-main", period_start="2026-12-01",
                period_end="2027-01-01",
            )
        self.conn.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
