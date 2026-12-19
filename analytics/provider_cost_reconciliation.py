"""Reconcile staged provider cost imports with task and billing evidence."""

from datetime import date

from analytics.fx import convert_to_rub
from analytics.provider_cost_import import reconcile_provider_costs
from analytics.financial_source_coverage import verify_financial_source_coverage
from analytics.financial_manifest_authenticity import (
    load_trusted_financial_manifest_public_keys,
    verify_signed_financial_manifest,
)
from analytics.financial_scope_authority import (
    FinancialScopeAuthorityVerificationError,
    load_trusted_financial_scope_authority_public_keys,
    verify_financial_scope_authority_attestation,
)


def _require_complete_authenticated_provenance(rows, provenance, document_digests):
    """Reject mixed signed/legacy entries before any invoice can be release-eligible.

    Authentication metadata is persisted on each normalized entry. A signed
    manifest attached to only some rows must not bless other rows/documents
    selected in the same reconciliation. Empty documents also fail closed:
    there is no entry-level authentication record to bind them to the import.
    """
    persisted_entry_count = sum(1 for _, _, entry_id, _ in rows if entry_id is not None)
    provenance_documents = {document for document, _ in provenance}
    if (len(provenance) != persisted_entry_count
            or provenance_documents != set(document_digests)):
        raise ValueError(
            "Every selected provider cost entry and document must carry authenticated provenance"
        )


def reconcile_imported_provider_costs(staging, ledger, *, provider, source_documents,
                                      expected_entry_ids=None, coverage_manifest=None,
                                      period_start=None, period_end=None,
                                      expected_source_system=None, expected_account_id=None):
    """Reconcile one provider's selected exports with the exact original debits.

    The caller supplies idle, separately authorized read connections. Supply
    all invoice entry IDs from independently verified documents for a final
    total. Each read is confined to the specified documents, tasks or debits.
    """
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("A provider is required")
    provider = provider.strip().lower()
    documents = _unique_identifiers(source_documents, "source documents")
    if not documents:
        raise ValueError("At least one provider cost source document is required")
    expected = None if expected_entry_ids is None else _unique_identifiers(expected_entry_ids, "invoice entry IDs")
    if expected is not None and not expected:
        raise ValueError("At least one independently verified invoice entry ID is required")
    coverage_inputs = (coverage_manifest is not None, period_start is not None, period_end is not None)
    if any(coverage_inputs) and not all(coverage_inputs):
        raise ValueError("Coverage manifest and both reporting period boundaries are required together")

    with staging.transaction():
        with staging.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT document.source_document, document.content_sha256,
                       entry.source_entry_id, entry.payload
                  FROM nabex_analytics.financial_import_documents document
                  LEFT JOIN nabex_analytics.financial_import_entries entry USING (document_id)
                 WHERE document.source_kind = 'provider_cost'
                   AND document.source_document = ANY(%s::text[])
                 ORDER BY document.source_document, entry.source_entry_id
                """,
                (list(documents),),
            )
            rows = cursor.fetchall()
            if {row[0] for row in rows} != documents:
                raise ValueError("Selected provider cost documents are missing")
            document_digests = {}
            entry_rows = []
            provenance = []
            for document, digest, entry_id, payload in rows:
                if document in document_digests and document_digests[document] != digest:
                    raise ValueError("Stored provider cost document digest is inconsistent")
                document_digests[document] = digest
                entry_rows.append((document, entry_id, payload))
                if entry_id is not None:
                    auth = payload.get("_nabex_source_authentication") if isinstance(payload, dict) else None
                    if isinstance(auth, dict):
                        provenance.append((document, auth))
            costs = _invoice_rows(entry_rows, provider)
            if expected is not None and {row["entry_id"] for row in costs} != expected:
                raise ValueError("Imported provider costs do not match independently verified invoice entry IDs")
            cursor.execute(
                """
                SELECT evidence.provider_task_id, evidence.model, evidence.charge_ref,
                       evidence.charge_reason, ARRAY (
                           SELECT latest.status
                             FROM nabex_analytics.provider_generation_status_events latest
                            WHERE latest.provider = evidence.provider
                              AND latest.provider_task_id = evidence.provider_task_id
                            ORDER BY latest.observed_at DESC FETCH FIRST 1 ROW WITH TIES
                       ) AS latest_statuses
                  FROM nabex_analytics.provider_generation_evidence evidence
                 WHERE evidence.provider = %s AND evidence.provider_task_id = ANY(%s::text[])
                """,
                (provider, list({row["generation_ref"] for row in costs})),
            )
            generations = [dict(generation_ref=task_id, provider=provider, model=model,
                                charge_ref=ref_id, charge_reason=reason,
                                status=statuses[0] if len(set(statuses)) == 1 else "unknown")
                           for task_id, model, ref_id, reason, statuses in cursor.fetchall()]

    charges, ambiguous_refs = _read_debits(ledger, generations)
    result = reconcile_provider_costs(costs, generations, charges)
    coverage = None
    authenticated_coverage = None
    if coverage_manifest is not None:
        coverage = verify_financial_source_coverage(
            costs, source_kind="provider_cost", period_start=period_start,
            period_end=period_end, documents=coverage_manifest,
        )
    if provenance:
        _require_complete_authenticated_provenance(rows, provenance, document_digests)
        if not expected_source_system or not expected_account_id or not period_start or not period_end:
            raise ValueError("Expected source system, account and reporting period are required for authenticated reconciliation")
        manifests = [item.get("manifest") for _, item in provenance]
        first_manifest = manifests[0]
        if not isinstance(first_manifest, dict) or any(item != first_manifest for item in manifests):
            raise ValueError("Provider cost rows do not share one consistent signed source manifest")
        if any(
            item.get("source_system") != expected_source_system
            or item.get("source_account_id") != expected_account_id
            or item.get("period_start") != period_start
            or item.get("period_end_exclusive") != period_end
            or item.get("raw_document_sha256") != document_digests.get(document)
            for document, item in provenance
        ):
            raise ValueError("Persisted financial provenance does not match expected source scope or document digest")
        if set(document_digests) != {
            item.get("source_document") for item in first_manifest.get("documents", [])
        }:
            raise ValueError("Selected documents do not exactly match the signed manifest")
        authenticated = verify_signed_financial_manifest(
            first_manifest, document_digests=document_digests,
            trusted_public_keys=load_trusted_financial_manifest_public_keys(),
            expected_source_kind="provider_cost", expected_source_system=expected_source_system,
            expected_account_id=expected_account_id, period_start=period_start,
            period_end_exclusive=period_end,
        )
        authenticated_coverage = verify_financial_source_coverage(
            costs, source_kind="provider_cost", period_start=period_start,
            period_end=period_end, documents=authenticated["documents"],
        )
        scope_attestations = [item.get("scope_authority_attestation") for _, item in provenance]
        if (scope_attestations and isinstance(scope_attestations[0], dict)
                and all(item == scope_attestations[0] for item in scope_attestations)):
            try:
                authority = verify_financial_scope_authority_attestation(
                    scope_attestations[0],
                    trusted_public_keys=load_trusted_financial_scope_authority_public_keys(),
                    expected_manifest_id=authenticated["manifest_id"],
                    expected_signing_key_id=authenticated["signing_key_id"],
                    expected_source_kind="provider_cost",
                    expected_source_system=expected_source_system,
                    expected_account_id=expected_account_id,
                    period_start=period_start,
                    period_end_exclusive=period_end,
                )
                authenticated_coverage["source_scope_authority_verified"] = True
                authenticated_coverage["scope_authority"] = authority
                authenticated_coverage["release_eligible"] = bool(authenticated_coverage["is_complete"])
            except FinancialScopeAuthorityVerificationError:
                authenticated_coverage["source_scope_authority_verified"] = False
                authenticated_coverage["scope_authority"] = None
                authenticated_coverage["release_eligible"] = False
        else:
            authenticated_coverage["source_scope_authority_verified"] = False
            authenticated_coverage["scope_authority"] = None
            authenticated_coverage["release_eligible"] = False
    result["source_coverage_verified"] = bool(authenticated_coverage and authenticated_coverage["is_complete"])
    result["source_coverage_authenticity_verified"] = bool(authenticated_coverage and authenticated["signature_verified"])
    result["source_coverage"] = authenticated_coverage or coverage
    ambiguous_tasks = {job["generation_ref"] for job in generations if job["charge_ref"] in ambiguous_refs}
    for issue in result["issues"]:
        if issue["reason"] == "charge_not_found" and issue["generation_ref"] in ambiguous_tasks:
            issue["reason"] = "charge_ambiguous"
    matched_ids = set(result["matched_entry_ids"])
    # Release only when persisted signature, immutable document digests,
    # exact account/period scope, signed row controls and ledger matches pass.
    result["invoice_verified"] = bool(
        result["source_coverage_verified"]
        and result["source_coverage_authenticity_verified"]
        and authenticated_coverage
        and authenticated_coverage.get("source_scope_authority_verified") is True
        and authenticated_coverage.get("release_eligible") is True
        and result["is_reconciled"]
    )
    # Internal staging evidence only; never expose these identifiers over MCP.
    result["matched_charge_refs"] = sorted({
        job["charge_ref"] for job in generations
        if any(cost["generation_ref"] == job["generation_ref"]
               and cost["entry_id"] in matched_ids for cost in costs)
    })
    # Model subtotals are also incomplete if any source line is unresolved.
    if not result["invoice_verified"] or not result["is_reconciled"]:
        result.update(is_reconciled=False, total_rub=None)
        for model in result["by_model"]:
            model["total_rub"] = None
    return result


def _invoice_rows(rows, provider):
    costs = []
    ids = set()
    for document, entry_id, payload in rows:
        if entry_id is None:
            continue
        if (not isinstance(payload, dict) or payload.get("entry_id") != entry_id
                or payload.get("source_document") != document or payload.get("provider") != provider):
            raise ValueError("Imported provider cost does not match its stored document or provider")
        if entry_id in ids:
            raise ValueError("Duplicate provider cost entry_id across documents")
        ref = payload.get("generation_ref")
        if not isinstance(ref, str) or not ref.strip() or ref != ref.strip():
            raise ValueError("Imported provider cost requires an exact generation reference")
        ids.add(entry_id)
        fx_fields = ("rate_to_rub", "rate_date", "rate_source")
        present_fx = [payload.get(field) is not None for field in fx_fields]
        if any(present_fx) and not all(present_fx):
            raise ValueError("Imported provider cost contains incomplete FX evidence")
        amount_rub = None
        if all(present_fx):
            try:
                rate_date = date.fromisoformat(payload["rate_date"])
            except (TypeError, ValueError):
                raise ValueError("Imported provider cost requires a valid rate date") from None
            amount_rub = convert_to_rub(payload.get("amount"), payload.get("currency"),
                                        payload["rate_to_rub"], rate_date, payload["rate_source"])["amount_rub"]
        costs.append({**payload, "amount_rub": amount_rub})
    return costs


def _read_debits(ledger, generations):
    if not generations:
        return [], set()
    with ledger.transaction():
        with ledger.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT requested.ref_id, requested.reason, min(ledger.delta_tokens), count(*)
                  FROM unnest(%s::text[], %s::text[]) AS requested(ref_id, reason)
                  JOIN public.bot_balance_ledger ledger
                    ON ledger.ref_id::text = requested.ref_id
                   AND ledger.reason = requested.reason AND ledger.delta_tokens < 0
                 GROUP BY requested.ref_id, requested.reason
                """,
                ([job["charge_ref"] for job in generations], [job["charge_reason"] for job in generations]),
            )
            rows = cursor.fetchall()
    return (
        [dict(ref_id=ref_id, reason=reason, delta_tokens=delta)
         for ref_id, reason, delta, count in rows if count == 1],
        {ref_id for ref_id, _, _, count in rows if count > 1},
    )


def _unique_identifiers(values, label):
    if not isinstance(values, (list, tuple)) or not all(
        isinstance(value, str) and value and value == value.strip() for value in values
    ):
        raise ValueError(f"Expected a list of canonical {label}")
    unique = set(values)
    if len(unique) != len(values):
        raise ValueError(f"Duplicate {label}")
    return unique
