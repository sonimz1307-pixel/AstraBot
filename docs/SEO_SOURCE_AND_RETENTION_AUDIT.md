# SEO financial source and retention audit

Status: read-only design review. No live data was read and no production behavior is authorized.

## Current synthetic source bridge
- T-Bank applied receipts call the existing `analytics.tbank_receipts` verifier and use exact integer kopecks.
- T-Bank cash refunds call the existing cash-outflow reconciler and require confirmed refund evidence, original order, bank payment reference, and effective timestamp.
- Payment fees reuse the existing fee reconciliation and require account-scoped payment references and explicit fee evidence.
- Provider generation costs reuse the existing provider-cost reconciler and FX conversion, then verify exact RUB amounts and generation references.
- Owner mappings are supplied as explicit synthetic evidence; unknown owners remain unattributed.
- Missing input is represented as unavailable (`None`), not a verified zero-row result.
- The adapter does not prove complete coverage of live bank statements, provider invoices, refunds, partner reversals, or operating expenses.

## Retention policy discrepancy — release blocker
The repository currently contains multiple different retention concepts:
- Source contract proposes up to 60 days for prospective touch records.
- Live preflight describes a 7-day + 1-second replay cutoff for pseudonym/deletion-time metadata.
- Synthetic Redis release fixture uses a 365-day review-history constant.
- Release policy says 365 days is fixture-only and not an approved live retention period.

These periods apply to different data classes and must not be conflated. There is no approved unified live retention schedule. No live capture, storage, release-history ledger, or production reporting may be enabled until the privacy owner approves a data-class-specific schedule, purpose, legal basis, deletion process, and backup handling. The 365-day value must remain fixture-only.

## Infrastructure read-only observations (2026-12-18)
- Existing Render Key Value `astrabot-queue` is available on Starter, Frankfurt, with journal-snapshot persistence and `volatile_ttl` eviction policy. It is shared infrastructure; no keyspace or values were inspected.
- Render staging PostgreSQL `nabex-analytics-mcp-staging-db` is available on the Free plan and reports expiry 2027-01-07. Capacity, backup retention, and restore guarantees were not established by this metadata.
- `nabex-backend-stage` is suspended. It was not resumed.
- `nabex-analytics-mcp-staging-niin` is configured on the Free plan, branch `feature/nabex-analytics`, auto-deploy disabled, and publicly reachable at the service layer. Its effective OAuth enforcement and route authorization were not verified in this review; treat this as a security verification gate, not evidence of exposure or vulnerability.
- No production database, Supabase rows, payment rows, Redis keys, values, secrets, or personal records were read.

## Required next checks
1. Confirm actual MCP OAuth enforcement and endpoint authorization using non-sensitive unauthenticated/authorized metadata probes only.
2. Confirm staging PostgreSQL backup/restore and expiry implications without changing service state.
3. Reconcile retention by data class with the privacy owner; do not choose a period in code.
4. Obtain authoritative coverage manifests for T-Bank receipts/refunds/fees, provider costs, partner reversals, and operating expenses before any live profitability statement.
5. Keep missing/unmatched amounts explicit and keep `profit_available=false` until completeness is proven.

## Decision
Synthetic prototype only. No real-person collection, financial-row access, live report, merge, or production deployment is authorized by this audit.
