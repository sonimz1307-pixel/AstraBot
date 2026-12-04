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
