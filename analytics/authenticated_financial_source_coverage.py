"""Fail-closed bridge from cryptographic manifest verification to coverage."""
from analytics.financial_manifest_authenticity import verify_signed_financial_manifest
from analytics.financial_source_coverage import verify_financial_source_coverage
from analytics.financial_scope_authority import (
    FinancialScopeAuthorityVerificationError,
    load_trusted_financial_scope_authority_public_keys,
    verify_financial_scope_authority_attestation,
)


def verify_authenticated_financial_source_coverage(
    entries, *, manifest, document_contents, trusted_public_keys,
    source_kind, source_system, account_id, period_start, period_end,
    scope_attestation=None,
):
    """Authenticate the signed document set before comparing parsed rows.

    The legacy coverage helper remains available for diagnostics, but this
    release-gated entry point never accepts caller-authored provenance strings
    as a substitute for a trusted signature and raw-document hash checks.
    """
    verified = verify_signed_financial_manifest(
        manifest,
        document_contents=document_contents,
        trusted_public_keys=trusted_public_keys,
        expected_source_kind=source_kind,
        expected_source_system=source_system,
        expected_account_id=account_id,
        period_start=period_start,
        period_end_exclusive=period_end,
    )
    result = verify_financial_source_coverage(
        entries,
        source_kind=source_kind,
        period_start=period_start,
        period_end=period_end,
        documents=verified["documents"],
    )
    result["manifest_authenticity_verified"] = True
    result["manifest_id"] = verified["manifest_id"]
    result["signing_key_id"] = verified["signing_key_id"]
    result["source_account_id"] = verified["source_account_id"]
    # Require a separate operator signature for the provider's complete
    # account-period enumeration. Provider manifest signature alone is not
    # enough to certify completeness across all source exports.
    authority_verified = False
    authority_details = None
    authority_error = (
        "authoritative source enumeration is not independently attested: "
        "signed source-scope authority attestation is missing"
    )
    try:
        authority_keys = load_trusted_financial_scope_authority_public_keys()
        authority_details = verify_financial_scope_authority_attestation(
            scope_attestation,
            trusted_public_keys=authority_keys,
            expected_manifest_id=verified["manifest_id"],
            expected_signing_key_id=verified["signing_key_id"],
            expected_source_kind=source_kind,
            expected_source_system=source_system,
            expected_account_id=account_id,
            period_start=period_start,
            period_end_exclusive=period_end,
        )
        authority_verified = True
    except FinancialScopeAuthorityVerificationError as exc:
        authority_error = (
            "authoritative source enumeration is not independently attested: " + str(exc)
        )
    result["source_scope_authority_verified"] = authority_verified
    result["scope_authority"] = authority_details
    result["release_eligible"] = bool(result["is_complete"] and authority_verified)
    result["release_block_reason"] = None if authority_verified else authority_error
    result["completeness_note"] = (
        "Provider signature, document hashes, row controls and operator source-scope "
        "authority verified."
        if authority_verified else
        "Provider signature and row controls verified; complete source scope is "
        "not independently attested. Evidence remains staging-only."
    )
    return result
