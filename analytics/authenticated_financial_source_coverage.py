"""Fail-closed bridge from cryptographic manifest verification to coverage."""
from analytics.financial_manifest_authenticity import verify_signed_financial_manifest
from analytics.financial_source_coverage import verify_financial_source_coverage


def verify_authenticated_financial_source_coverage(
    entries, *, manifest, document_contents, trusted_public_keys,
    source_kind, source_system, account_id, period_start, period_end,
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
    # Cryptographic integrity and row-level coverage do not prove that the
    # signer enumerated every account/export in the provider's system. Until
    # operator-governed signer scope and authoritative enumeration are
    # independently attested, this evidence is diagnostic/staging-only.
    result["source_scope_authority_verified"] = False
    result["release_eligible"] = False
    result["release_block_reason"] = (
        "trusted signer scope and authoritative source enumeration are not independently attested"
    )
    result["completeness_note"] = (
        "Signature and document hashes verified; row counts and original-currency "
        "totals checked. Full source scope is not independently attested; "
        "this evidence is not release-eligible."
    )
    return result
