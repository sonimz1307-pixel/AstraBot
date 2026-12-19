"""Reconcile staged provider cost imports with task and billing evidence."""

from datetime import date

from analytics.fx import convert_to_rub
from analytics.provider_cost_import import reconcile_provider_costs
from analytics.financial_source_coverage import verify_financial_source_coverage


def reconcile_imported_provider_costs(staging, ledger, *, provider, source_documents,
                                      expected_entry_ids=None, coverage_manifest=None,
                                      period_start=None, period_end=None):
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
                SELECT document.source_document, entry.source_entry_id, entry.payload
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
            costs = _invoice_rows(rows, provider)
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
    if coverage_manifest is not None:
        coverage = verify_financial_source_coverage(
            costs, source_kind="provider_cost", period_start=period_start,
            period_end=period_end, documents=coverage_manifest,
        )
    # This legacy coverage manifest is caller-supplied diagnostic evidence,
    # not a cryptographically authenticated source assertion. It may help
    # explain count/amount mismatches, but must never certify invoice scope.
    result["source_coverage_verified"] = False
    result["source_coverage_authenticity_verified"] = False
    result["source_coverage"] = coverage
    ambiguous_tasks = {job["generation_ref"] for job in generations if job["charge_ref"] in ambiguous_refs}
    for issue in result["issues"]:
        if issue["reason"] == "charge_not_found" and issue["generation_ref"] in ambiguous_tasks:
            issue["reason"] = "charge_ambiguous"
    matched_ids = set(result["matched_entry_ids"])
    # No signed source manifest + raw document bytes are verified at this
    # reconciliation boundary yet. Keep this release gate closed even when
    # caller-provided counts and totals happen to match.
    result["invoice_verified"] = False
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
