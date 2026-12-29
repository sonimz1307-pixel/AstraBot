"""Cryptographically verify signed financial source manifests.

A matching row count/hash is not source authenticity. This module verifies an
Ed25519 signature from an explicitly trusted source key, binds the signed
manifest to the requested source/account/reporting window, and checks every
supplied document's raw SHA-256 digest before producing coverage controls.

A valid signature authenticates the manifest issuer's claims; it does not by
itself prove that the issuer enumerated every account/export in its system.
That scope must be established by the trusted key's governance and the signed
manifest's account/period declarations.
"""
import base64
import hashlib
import json
import os
import re
from datetime import date, datetime


_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FinancialManifestVerificationError(ValueError):
    """Raised when source-manifest provenance or document integrity is unproven."""


def _canonical_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _calendar_date(value, field):
    if not isinstance(value, str):
        raise FinancialManifestVerificationError(f"{field} must be an ISO calendar date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise FinancialManifestVerificationError(
            f"{field} must be an ISO calendar date"
        ) from None
    if parsed.isoformat() != value:
        raise FinancialManifestVerificationError(f"{field} must be canonical YYYY-MM-DD")
    return parsed



def load_trusted_financial_manifest_public_keys(environ=None):
    """Load operator-managed Ed25519 public keys from deployment environment.

    NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON must be a JSON object mapping
    canonical key IDs to base64-encoded 32-byte public keys. This setting must
    be controlled by deployment operators, never by an import request.
    """
    env = os.environ if environ is None else environ
    raw = env.get("NABEX_FINANCIAL_MANIFEST_PUBLIC_KEYS_JSON")
    if not isinstance(raw, str) or not raw.strip():
        raise FinancialManifestVerificationError(
            "Trusted financial manifest public-key registry is not configured"
        )

    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise FinancialManifestVerificationError(
                    "Trusted public-key registry contains duplicate key IDs"
                )
            result[key] = value
        return result

    try:
        registry = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except FinancialManifestVerificationError:
        raise
    except (ValueError, TypeError):
        raise FinancialManifestVerificationError(
            "Trusted public-key registry is not valid JSON"
        ) from None
    if not isinstance(registry, dict) or not registry:
        raise FinancialManifestVerificationError(
            "Trusted public-key registry must be a non-empty JSON object"
        )
    validated = {}
    for key_id, encoded_key in registry.items():
        if (not isinstance(key_id, str) or not key_id
                or key_id != key_id.strip()
                or not isinstance(encoded_key, str)):
            raise FinancialManifestVerificationError(
                "Trusted public-key registry contains an invalid entry"
            )
        try:
            public_key = base64.b64decode(encoded_key, validate=True)
        except (ValueError, TypeError):
            raise FinancialManifestVerificationError(
                "Trusted public-key registry contains invalid base64"
            ) from None
        if len(public_key) != 32:
            raise FinancialManifestVerificationError(
                "Trusted Ed25519 public keys must be exactly 32 bytes"
            )
        validated[key_id] = encoded_key
    return validated

def verify_signed_financial_manifest(
    manifest, *, document_contents=None, document_digests=None, trusted_public_keys,
    expected_source_kind, expected_source_system, expected_account_id,
    period_start, period_end_exclusive,
):
    """Verify an Ed25519-signed manifest and bind its documents to raw bytes.

    trusted_public_keys maps key IDs to base64-encoded 32-byte Ed25519 public
    keys. The signature is base64-encoded and covers canonical JSON of every
    manifest field except 'signature'. document_contents maps canonical
    document names to their original str/bytes content.
    """
    if not isinstance(manifest, dict):
        raise FinancialManifestVerificationError("Signed manifest must be an object")
    required = {
        "manifest_id", "version", "source_kind", "source_system",
        "source_account_id", "period_start", "period_end_exclusive",
        "issued_at", "signing_key_id", "documents", "signature",
    }
    if set(manifest) != required:
        raise FinancialManifestVerificationError("Manifest fields are missing or unexpected")
    if manifest["version"] != 1 or type(manifest["version"]) is not int:
        raise FinancialManifestVerificationError("Unsupported manifest version")
    for field in ("manifest_id", "source_kind", "source_system", "source_account_id"):
        value = manifest[field]
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise FinancialManifestVerificationError(f"Manifest {field} must be a canonical non-empty string")
    issued_at = manifest["issued_at"]
    if not isinstance(issued_at, str):
        raise FinancialManifestVerificationError("Manifest issued_at is required")
    try:
        timestamp = datetime.fromisoformat(issued_at.replace("Z", "+00:00"))
    except ValueError:
        raise FinancialManifestVerificationError("Manifest issued_at must be an ISO timestamp") from None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise FinancialManifestVerificationError("Manifest issued_at timestamp requires a timezone")

    key_id = manifest["signing_key_id"]
    if not isinstance(key_id, str) or not key_id.strip():
        raise FinancialManifestVerificationError("Manifest signing key ID is required")
    if not isinstance(trusted_public_keys, dict):
        raise FinancialManifestVerificationError("Trusted public-key registry is unavailable")
    encoded_key = trusted_public_keys.get(key_id)
    if not isinstance(encoded_key, str):
        raise FinancialManifestVerificationError("Manifest signer is not in the trusted key registry")
    if not isinstance(manifest["signature"], str):
        raise FinancialManifestVerificationError("Manifest signature encoding is invalid")
    try:
        public_key = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(manifest["signature"], validate=True)
    except (ValueError, TypeError):
        raise FinancialManifestVerificationError("Manifest key or signature encoding is invalid") from None
    if len(public_key) != 32 or len(signature) != 64:
        raise FinancialManifestVerificationError("Invalid Ed25519 public key or signature length")
    signed_payload = {key: value for key, value in manifest.items() if key != "signature"}
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, _canonical_json(signed_payload)
        )
    except ImportError:
        raise FinancialManifestVerificationError("Ed25519 verification dependency is unavailable") from None
    except Exception:
        raise FinancialManifestVerificationError("Financial source manifest signature is invalid") from None

    for field, expected in (
        ("source_kind", expected_source_kind),
        ("source_system", expected_source_system),
        ("source_account_id", expected_account_id),
    ):
        if not isinstance(manifest[field], str) or manifest[field] != expected:
            raise FinancialManifestVerificationError(f"Manifest {field} does not match expected scope")
    start = _calendar_date(manifest["period_start"], "period_start")
    end = _calendar_date(manifest["period_end_exclusive"], "period_end_exclusive")
    expected_start = _calendar_date(period_start, "expected period_start")
    expected_end = _calendar_date(period_end_exclusive, "expected period_end_exclusive")
    if start >= end or (start, end) != (expected_start, expected_end):
        raise FinancialManifestVerificationError("Manifest reporting period does not match requested period")

    docs = manifest["documents"]
    if not isinstance(docs, list) or not docs:
        raise FinancialManifestVerificationError("Signed manifest must enumerate documents")
    if (document_contents is None) == (document_digests is None):
        raise FinancialManifestVerificationError(
            "Supply exactly one of original source documents or immutable document digests"
        )
    if document_contents is not None and not isinstance(document_contents, dict):
        raise FinancialManifestVerificationError("Original source documents are required")
    if document_digests is not None and not isinstance(document_digests, dict):
        raise FinancialManifestVerificationError("Immutable source document digests are required")
    document_names = []
    for item in docs:
        if not isinstance(item, dict) or set(item) != {
            "source_document", "content_sha256", "entry_count", "totals_by_currency"
        }:
            raise FinancialManifestVerificationError("Signed document control is malformed")
        name = item["source_document"]
        if not isinstance(name, str) or not name or name != name.strip() or name in document_names:
            raise FinancialManifestVerificationError("Signed document names must be unique and canonical")
        document_names.append(name)
    supplied_names = set(document_contents if document_contents is not None else document_digests)
    if supplied_names != set(document_names):
        raise FinancialManifestVerificationError("Supplied documents do not exactly match signed manifest scope")

    controls = []
    seen = set()
    for item in docs:
        if not isinstance(item, dict) or set(item) != {
            "source_document", "content_sha256", "entry_count", "totals_by_currency"
        }:
            raise FinancialManifestVerificationError("Signed document control is malformed")
        name = item["source_document"]
        digest = item["content_sha256"]
        count = item["entry_count"]
        totals = item["totals_by_currency"]
        if not isinstance(name, str) or not name or name != name.strip() or name in seen:
            raise FinancialManifestVerificationError("Signed document names must be unique and canonical")
        seen.add(name)
        if not isinstance(digest, str) or not _HEX_SHA256.fullmatch(digest):
            raise FinancialManifestVerificationError("Signed document SHA-256 is invalid")
        if type(count) is not int or count < 0:
            raise FinancialManifestVerificationError("Signed document entry_count must be nonnegative")
        if not isinstance(totals, dict):
            raise FinancialManifestVerificationError("Signed document currency totals are required")
        if document_digests is not None:
            actual_digest = document_digests[name]
        else:
            content = document_contents[name]
            if not isinstance(content, (str, bytes)) or not content:
                raise FinancialManifestVerificationError("Original source document bytes are required")
            raw = content.encode("utf-8") if isinstance(content, str) else content
            actual_digest = hashlib.sha256(raw).hexdigest()
        if not isinstance(actual_digest, str) or not _HEX_SHA256.fullmatch(actual_digest):
            raise FinancialManifestVerificationError("Stored source document digest is invalid")
        if actual_digest != digest:
            raise FinancialManifestVerificationError(
                f"Source document content hash mismatch: {name}"
            )
        controls.append({
            "source_document": name,
            "content_sha256": digest,
            "control_entry_count": count,
            "control_totals_by_currency": totals,
            "manifest_source": manifest["source_system"],
            "manifest_reference": manifest["manifest_id"],
            "manifest_signing_key_id": key_id,
            "manifest_signature_verified": True,
            "manifest_content_sha256": hashlib.sha256(
                _canonical_json(signed_payload)
            ).hexdigest(),
        })

    return {
        "manifest_id": manifest["manifest_id"],
        "source_kind": expected_source_kind,
        "source_system": expected_source_system,
        "source_account_id": expected_account_id,
        "period_start": start,
        "period_end_exclusive": end,
        "signing_key_id": key_id,
        "signature_verified": True,
        "document_count": len(controls),
        "documents": controls,
        "scope_note": (
            "Signature and document hashes verified. Completeness across all "
            "provider accounts/exports still depends on trusted signer scope and "
            "the manifest issuer's authoritative enumeration."
        ),
    }
