"""Verify operator-signed authority for complete financial source enumeration.

This governance assertion is separate from the provider's signed manifest.
It must be signed by a separately trusted operator key after the provider's
account/export enumeration method has been independently reviewed.
"""
import base64
import json
import os
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class FinancialScopeAuthorityVerificationError(ValueError):
    """Raised when source-scope authority is missing or untrusted."""


def _canonical_json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _timestamp(value, field):
    if not isinstance(value, str) or not value:
        raise FinancialScopeAuthorityVerificationError(
            f"{field} must be a timezone-aware ISO timestamp"
        )
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        raise FinancialScopeAuthorityVerificationError(
            f"{field} must be a timezone-aware ISO timestamp"
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise FinancialScopeAuthorityVerificationError(
            f"{field} must include a timezone"
        )
    return parsed.astimezone(timezone.utc)


def load_trusted_financial_scope_authority_public_keys(environ=None):
    """Load operator-only authority keys; never accept keys from an import request."""
    env = os.environ if environ is None else environ
    raw = env.get("NABEX_FINANCIAL_SCOPE_AUTHORITY_PUBLIC_KEYS_JSON")
    if not isinstance(raw, str) or not raw.strip():
        raise FinancialScopeAuthorityVerificationError(
            "Trusted financial scope authority registry is not configured"
        )

    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise FinancialScopeAuthorityVerificationError(
                    "Scope authority registry contains duplicate key IDs"
                )
            result[key] = value
        return result

    try:
        registry = json.loads(raw, object_pairs_hook=reject_duplicates)
    except FinancialScopeAuthorityVerificationError:
        raise
    except (ValueError, TypeError):
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority registry is not valid JSON"
        ) from None
    if not isinstance(registry, dict) or not registry:
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority registry must be a non-empty JSON object"
        )

    validated = {}
    for key_id, encoded in registry.items():
        if (not isinstance(key_id, str) or not key_id
                or key_id != key_id.strip() or not isinstance(encoded, str)):
            raise FinancialScopeAuthorityVerificationError(
                "Scope authority registry contains an invalid entry"
            )
        try:
            raw_key = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise FinancialScopeAuthorityVerificationError(
                "Scope authority registry contains invalid base64"
            ) from None
        if len(raw_key) != 32:
            raise FinancialScopeAuthorityVerificationError(
                "Trusted scope authority Ed25519 keys must be exactly 32 bytes"
            )
        validated[key_id] = encoded
    return validated


def verify_financial_scope_authority_attestation(
    attestation, *, trusted_public_keys, expected_manifest_id,
    expected_signing_key_id, expected_source_kind, expected_source_system,
    expected_account_id, period_start, period_end_exclusive, as_of=None,
):
    """Verify an operator attestation bound to one exact source manifest and period."""
    if not isinstance(attestation, dict):
        raise FinancialScopeAuthorityVerificationError(
            "A signed source-scope authority attestation is required"
        )
    required = {
        "attestation_id", "version", "authority_key_id",
        "subject_signing_key_id", "manifest_id", "source_kind",
        "source_system", "source_account_id", "period_start",
        "period_end_exclusive", "enumeration_method",
        "enumeration_reference", "complete_export", "issued_at",
        "expires_at", "signature",
    }
    if set(attestation) != required:
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority attestation fields are incomplete or unexpected"
        )
    if type(attestation["version"]) is not int or attestation["version"] != 1:
        raise FinancialScopeAuthorityVerificationError(
            "Unsupported scope authority attestation version"
        )
    for field in (
        "attestation_id", "authority_key_id", "subject_signing_key_id",
        "manifest_id", "source_kind", "source_system", "source_account_id",
        "enumeration_method", "enumeration_reference",
    ):
        value = attestation[field]
        if not isinstance(value, str) or not value or value != value.strip():
            raise FinancialScopeAuthorityVerificationError(
                f"Scope authority {field} must be a canonical non-empty string"
            )
    if attestation["complete_export"] is not True:
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority does not attest a complete account-period export"
        )
    expected = {
        "subject_signing_key_id": expected_signing_key_id,
        "manifest_id": expected_manifest_id,
        "source_kind": expected_source_kind,
        "source_system": expected_source_system,
        "source_account_id": expected_account_id,
        "period_start": period_start,
        "period_end_exclusive": period_end_exclusive,
    }
    for field, value in expected.items():
        if attestation[field] != value:
            raise FinancialScopeAuthorityVerificationError(
                f"Scope authority {field} does not match the verified manifest"
            )

    key_id = attestation["authority_key_id"]
    encoded_key = trusted_public_keys.get(key_id) if isinstance(trusted_public_keys, dict) else None
    if not isinstance(encoded_key, str):
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority signer is not in the operator trust registry"
        )
    try:
        public_key = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(attestation["signature"], validate=True)
        if len(public_key) != 32 or len(signature) != 64:
            raise ValueError
        payload = {key: value for key, value in attestation.items() if key != "signature"}
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, _canonical_json(payload)
        )
    except (ValueError, TypeError, InvalidSignature):
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority signature is invalid"
        ) from None

    issued = _timestamp(attestation["issued_at"], "issued_at")
    expires = _timestamp(attestation["expires_at"], "expires_at")
    now = datetime.now(timezone.utc) if as_of is None else _timestamp(as_of, "as_of")
    if expires <= issued or now < issued or now >= expires:
        raise FinancialScopeAuthorityVerificationError(
            "Scope authority attestation is not currently valid"
        )
    return {
        "verified": True,
        "attestation_id": attestation["attestation_id"],
        "authority_key_id": key_id,
        "enumeration_method": attestation["enumeration_method"],
        "enumeration_reference": attestation["enumeration_reference"],
        "expires_at": expires.isoformat(),
    }
