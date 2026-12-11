# NABEX Analytics — staging verification (2026-12-08)

## Executive status

The ChatGPT integration is connected to the isolated NABEX Analytics Staging MCP service. The staging data path and access controls have been exercised with synthetic data. Production data is **not** connected.

No changes were made to `main`, Supabase, the production backend, or production infrastructure. No production deployment was performed.

## ChatGPT and OAuth

- ChatGPT plugin: `NABEX Analytics Staging`
- Connection: completed by the user on 2026-12-08
- Authorization: WorkOS Staging OAuth
- MCP resource: `https://nabex-analytics-mcp-staging-niin.onrender.com/mcp`
- Scope: `analytics:read`
- Exposed tools: `get_clients`, `get_metrics`
- No write, refund, balance adjustment, arbitrary SQL, or customer-level lookup tool is exposed.

A live `get_metrics` call succeeded for a non-overlapping date range and returned an empty aggregate result for that range. A repeated/overlapping request was rejected by the query-budget guard, as designed.

## Staging infrastructure

- MCP service: `nabex-analytics-mcp-staging-niin`
- Host: Render
- Branch: `feature/nabex-analytics`
- Automatic deployment: disabled
- Database: separate Render PostgreSQL staging instance
- Database contents: synthetic test data only
- Reader: dedicated MCP PostgreSQL login
- Bootstrap service log: `Synthetic staging data verified using dedicated PostgreSQL reader login`

The bootstrap code verifies that the dedicated reader can query approved aggregate views while raw source tables remain inaccessible. The external PostgreSQL IP allowlist is empty. Direct SQL access through the Render connector was therefore unavailable; the allowlist was deliberately not opened.

The Render PostgreSQL instance is on the Free plan and is scheduled to expire on 2027-01-07. It must be replaced or its plan changed before that date if staging is to remain available.

## Privacy and metric output hardening

The minimum cohort threshold is five events and five distinct customers. Internal supporting-customer counts are removed from MCP responses.

Migration `013_metric_subgroup_privacy.sql` adds customer-support counts for:
- duplicate payment rows;
- conflicting payment amounts;
- unresolved payment amounts;
- unknown revenue amounts.

The response sanitizer omits each visible subgroup count unless its own supporting customer cohort meets the threshold. Existing amount checks continue to suppress a monetary subtotal when its own amount-bearing cohort is too small. Provider evidence continues to suppress a complete day/provider/model cohort if any status bucket is too small.

The regression suite covers missing support counts, small subgroup counts, amount-specific cohorts, canonical customer resolution, and read-only database access.

Migration 013 was applied to the synthetic staging PostgreSQL database on 2026-12-08. The temporary Render bootstrap service audited reader privileges and was then suspended. Staging MCP deployment `dep-dcc2hb7avr4c73f08nbg` is live on commit `d6df639a83b9aa198b2dbbfe7342cb6e31a9428e`. An unauthenticated request returned HTTP 401. An authenticated ChatGPT `payment_reconciliation` query for 2026-10-19 returned a valid empty result.

## Live WorkOS role verification (2026-12-09, UTC+4)

- At 01:09 UTC+4, a local OAuth client obtained a WorkOS Staging token for an active Test Organization account with the `member` role. The client checked the intended identity, role, and OAuth context before sending `POST /mcp` to Render.
- The service returned HTTP 401 before analytics access. Its log confirmed the cause: `Analytics MCP OAuth denied: required administrative role missing`.
- The temporary loopback redirect and test client credential were removed from the WorkOS staging application. The original ChatGPT redirect and credential were verified in WorkOS afterward.
- Temporary role-denial diagnostics were disabled on the same code revision. Render deploy `dep-dcc75ds0916s73cqj4pg` reached `live`, and `/healthz` returned HTTP 200 after rollout.
- After cleanup, ChatGPT successfully called `get_metrics` as Admin for `payment_reconciliation` on 2026-03-11 (Moscow dates). The range returned an empty aggregate. Previously requested snapshots and overlapping periods were rejected by the query budget.

## CI evidence

- CI #888 — SUCCESS on the previous staging integration commit.
- CI #891 — SUCCESS on commit `f4b23b255e375014380605a850f11ab2dbd9b7c5`.
- Analytics test suite: 404 tests, all passed.
- PostgreSQL tests include the updated subgroup support columns and the restricted-reader checks.
- CI #893 passed with the HTTP integration test that checks `Member` access is rejected before connecting to PostgreSQL. The separate live WorkOS check is documented above.
- CI #894 passed for the staging migration runner. The staging rollout was triggered manually.

## Production architecture and remaining gate

The current AstraBot backend service is still a separate Render service on branch `main` with automatic deployment enabled. Its application code uses the Supabase API client for production data access. The Timeweb-hosted website and the staging MCP service are separate components.

The MCP service currently reads only the synthetic Render staging database. It has no production database connection, no production reader credential, and no production customer or financial data.

To enable real administrative analytics, one of these paths must be explicitly approved:

1. Provision a dedicated read-only PostgreSQL role and aggregate-view access on the actual production database, then configure a separate production MCP data source. This changes production database permissions.
2. Add a narrowly scoped, authenticated read-only analytics endpoint to the AstraBot backend and deploy that backend change. This requires approval for backend code deployment.

Until the user explicitly authorizes one of those production paths, keep the current restrictions: no `main` changes, no Supabase changes, no production deployment, and no paid generations.

## Next steps

1. Decide which production data-access path is acceptable.
2. Confirm the physical host and connection boundary of the current production Supabase API; the API client configuration alone does not establish where the database is physically hosted.
3. Only after approval, prepare the production reader/API path, validate least privilege, and perform a read-only end-to-end test.
4. Replace the expiring Free staging database before 2027-01-07 if the staging service is to be retained.
