# NABEX Analytics remote MCP — deployment preparation only

No deployment or database migration is performed by this document.

## Render web service

Create a separate Python web service from branch `feature/nabex-analytics`.
- Root directory: repository root
- Build: `pip install -r analytics/requirements.txt`
- Start: `python -m analytics.remote_mcp`
- Health check: configure only after a dedicated unauthenticated health endpoint is added.
- Do not reuse AstraBot's ADMIN_TOKEN, Supabase service-role key, or bot secrets.

## Required environment

- `NABEX_OAUTH_ISSUER`: HTTPS issuer URL of an independently operated OAuth authorization server.
- `NABEX_OAUTH_RESOURCE`: exact HTTPS MCP resource URL, e.g. `https://<service-host>/mcp`.
- `NABEX_OAUTH_JWKS`: HTTPS JWKS endpoint belonging to that issuer.
- `NABEX_ANALYTICS_DSN`: dedicated PostgreSQL login for analytics only; never a service-role credential.

The authorization server must issue RS256 access tokens with exp, iss, aud, sub, and scope containing analytics:read. Register the MCP resource as the token audience. Configure authorization-code + PKCE for ChatGPT clients; never use client secrets embedded in a client. Rotate signing keys with overlapping JWKS publication.

## Important readiness gaps

This service validates JWTs but does not implement an OAuth authorization server, dynamic client registration, protected-resource metadata, or a user consent UI. Those must be supplied by a real OAuth provider and verified against the target ChatGPT MCP client before production.

The current query layer connects with a DSN but does not itself create or grant a least-privilege PostgreSQL role. A DBA must provision a dedicated login and grant SELECT only on reviewed aggregate views. No production SQL is applied automatically.

## Financial interpretation

- YooKassa payment intents store amount_rub and payment_id in application recovery state. The inspected balance ledger views do not prove settlement, YooKassa fees, chargebacks, or cash refunds.
- provider_cost_usd in the ledger is an estimate field; it is not an invoice or provider billing export.
- Topaz pricing and Seedance formulas in the source are tariff estimates, not observed invoices.
- Missing costs, fees, refunds, taxes, or operating expense must remain unknown; do not replace missing evidence with zero.
- `financial_statement.statement` returns a complete cash surplus only when every required amount is supplied. This is a calculation primitive, not a booked financial report.

Before production, ingest authenticated provider usage/billing exports and YooKassa payout/fee/refund reports into a separately reviewed staging schema, reconcile by immutable provider/payment IDs, then add tests against those source formats.


## Provider-generation evidence staging schema (not applied)

`sql/005_provider_generation_evidence.sql` creates two append-only tables in the isolated `nabex_analytics` schema:

- `provider_generation_evidence`: immutable mapping of provider task ID, AstraBot internal job ID, original token charge reference and exact charge reason.
- `provider_generation_status_events`: append-only observations of provider task status over time.

The migration grants no writer or reader privileges. A DBA must separately provision a dedicated ingestion role with INSERT-only privileges on these tables and sequence usage as required, while the analytics reader must receive no access to the raw evidence tables. The disposable PostgreSQL test explicitly revokes raw-table access from its analytics reader role. Do not apply this migration to Supabase or production under the current project restrictions.

The existing Redis reliable-job-state helper has a default three-day TTL and its JSON read/merge/write path is not an immutable accounting journal. It may support short-lived worker recovery, but it must not be treated as the long-term source of financial evidence. The staging PostgreSQL tables are a proposed durable evidence boundary; no runtime ingestion adapter is connected yet.


## Provider evidence aggregate view (migration 007; staging only)

The dashboard can read `provider_evidence`, an aggregate-only view grouped by Moscow day, provider, model and latest observed status. It exposes counts only; provider task IDs, internal job IDs and token charge references remain hidden. Missing status observations are reported as `unknown`.

After applying migration 007 in a disposable/staging analytics database, grant the dedicated reader role SELECT on `nabex_analytics.daily_provider_evidence` only. Do not grant it SELECT on `provider_generation_evidence` or `provider_generation_status_events`. Verify this separation with the role/privilege tests before considering any production configuration.
