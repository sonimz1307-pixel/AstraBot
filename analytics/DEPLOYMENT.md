# NABEX Analytics remote MCP — deployment preparation only

No deployment or database migration is performed by this document.

## Timeweb staging runtime-role bootstrap — prepared, not executed

The separate Timeweb staging host is `nabex-supabase-stage`; its PostgreSQL container is `supabase-db`. The reviewed source database is `postgres`, and the isolated query-budget database is `nabex_analytics_budget`. This is a separate target from the existing Render synthetic-data MCP staging service.

`timeweb_staging_runtime_setup.sh` is an operator-invoked, guarded bootstrap for that host only. It refuses to run on another hostname, requires PostgreSQL to have no public port binding (loopback-only bindings are accepted), and checks the existing NOLOGIN permission role, view owner, all twelve aggregate views used by the MCP reader, the budget table and SECURITY DEFINER function, and the absence of direct reader access to source/budget tables. If any check fails, it stops before creating the runtime role.

When the checks pass, the script creates `nabex_analytics_runtime` as LOGIN/NOINHERIT, grants membership in `nabex_analytics_mcp` (which remains NOLOGIN), grants database CONNECT, and enables connections to `nabex_analytics_budget` while preserving the existing PUBLIC CONNECT revocation. It verifies both database logins and effective privileges without calling the budget function or reading financial/customer rows. It writes the two internal Docker-network DSNs and a new subject HMAC key to `/root/nabex-analytics-mcp-staging-db.env` with mode 0600; secret values are not printed. The database ports remain unpublished on public interfaces.

Run only from the root console on `nabex-supabase-stage`:

```bash
bash analytics/timeweb_staging_runtime_setup.sh
```

The script does not apply analytics migrations, create missing aggregate views, change billing rows, deploy the MCP container, configure WorkOS OAuth, change DNS/TLS, or touch production. If one of the twelve views is missing, stop and review the staging schema before proceeding. The script has been added to the feature branch but has **not** been run; no Timeweb role or database change is claimed.

The MCP container must join the Docker network recorded in the generated env file. The prepared image runs as non-root, checks both database connections before starting, and the Compose file binds its HTTP port to `127.0.0.1:8877` only. It does not expose PostgreSQL or the MCP service publicly.

After the database bootstrap succeeds, copy the OAuth template to the root-only host path and fill it with the existing WorkOS STAGING issuer, JWKS, client ID, organization ID and administrator role. Choose and configure the final HTTPS staging resource URL first; `NABEX_OAUTH_RESOURCE` must exactly match that URL and end in `/mcp`. Do not reuse the Render URL or the existing frontend-manager resource.

From a checkout of this branch on the staging host, after the OAuth file is complete, validate and start the local-only service:

```bash
install -m 600 analytics/timeweb-staging-oauth.env.example /root/nabex-analytics-mcp-staging-oauth.env
# Edit /root/nabex-analytics-mcp-staging-oauth.env using WorkOS STAGING values.
docker compose --env-file /root/nabex-analytics-mcp-staging-db.env -f analytics/timeweb-staging.compose.yml config >/dev/null
docker compose --env-file /root/nabex-analytics-mcp-staging-db.env -f analytics/timeweb-staging.compose.yml up -d --build
curl --fail --silent http://127.0.0.1:8877/healthz
```

This last step is not yet executed. A public HTTPS MCP resource URL, reverse-proxy route and matching WorkOS staging audience must be configured separately before ChatGPT can connect to the Timeweb-hosted service.

## Render web service

Use the [staging Blueprint](render-mcp-staging.yaml) to prepare a separate web service named `nabex-analytics-mcp-staging`. When creating its Render plan, select the `feature/nabex-analytics` branch and set **Blueprint Path** to `analytics/render-mcp-staging.yaml`. Leave Blueprint Auto Sync off and review the plan before applying it. The service uses Render's Free plan for staging and disables automatic deploys and previews.

The Blueprint defines one MCP web service. Supply the internal PostgreSQL DSN for the dedicated analytics reader and the WorkOS settings in the initial setup form. Use a password-free DSN. The staging reader environment group supplies the password, and Render generates the subject HMAC key for this service. The start command sets `NABEX_OAUTH_RESOURCE` from Render's assigned HTTPS URL and verifies the PostgreSQL login before starting. Use that exact `/mcp` URL in WorkOS before testing ChatGPT. Use the existing source schema and privilege checks against the isolated staging database, then run `python -m analytics.oauth_preflight` against the staging URLs.

Manual service settings
- Root directory: repository root
- Build: `pip install -r analytics/requirements.txt`
- Start: `python -m analytics.remote_mcp`
- Port: `8000`
- Health check: `/healthz` (HTTP 200, process liveness only). This public endpoint returns only a fixed status and does not check database, JWKS, or provider availability. It does not replace authenticated readiness verification.
- Do not reuse AstraBot's ADMIN_TOKEN, Supabase service-role key, or bot secrets.

## Required environment

- `NABEX_OAUTH_ISSUER`: canonical HTTPS issuer URL of an independently operated OAuth authorization server, preserving the trailing-slash convention advertised by its discovery document. The JWT `iss` claim and authorization-server metadata must match this value exactly. Access tokens must also include a non-empty OAuth client identifier in `client_id` or `azp`; `sub` is not used as a substitute for the client identity.
- `NABEX_OAUTH_RESOURCE`: exact HTTPS MCP resource URL ending in `/mcp`, e.g. `https://<service-host>/mcp`. Use the same URL as the OAuth audience. Omit a trailing slash and query string.
- `NABEX_OAUTH_JWKS`: HTTPS JWKS endpoint belonging to that issuer.
- `NABEX_OAUTH_ALLOWED_CLIENT_IDS`: comma-separated exact OAuth client IDs approved for the administrative ChatGPT connection. For the predefined WorkOS client use the dashboard-issued client ID. The server rejects tokens from every other client, even when the scope is valid.
- `NABEX_OAUTH_REQUIRED_ROLE`: exact administrator role slug that must appear in the signed `roles` claim.
- `NABEX_OAUTH_ALLOWED_ORG_IDS`: comma-separated exact WorkOS organization IDs authorized for NABEX administrative analytics. Empty allowlists fail startup.
- `NABEX_ANALYTICS_MCP_DSN`: dedicated PostgreSQL login for analytics only; never a service-role credential.
- `NABEX_ANALYTICS_SUBJECT_HMAC_KEY`: independent random secret of at least 32 UTF-8 bytes used to pseudonymize the verified OAuth subject for query-budget accounting. Never log or commit it.

Startup checks that the dedicated database DSN and a subject HMAC key of at least 32 UTF-8 bytes are configured. These checks are local. Verify actual database connectivity, role grants and an OAuth exchange separately in staging.

The authorization server must issue RS256 access tokens with exp, iss, aud, sub, and scope containing analytics:read. Register the MCP resource as the token audience. Configure authorization-code + PKCE for ChatGPT clients; never use client secrets embedded in a client. Rotate signing keys with overlapping JWKS publication.

## Important readiness gaps

This service validates JWTs and publishes RFC 9728 protected-resource metadata at `/.well-known/oauth-protected-resource/mcp`. It does not implement an OAuth authorization server, dynamic client registration, or a user consent UI. Those must be supplied by a real OAuth provider and verified against the target ChatGPT MCP client before production.

The remote query layer connects with a dedicated DSN but does not itself create or grant a least-privilege PostgreSQL role. A DBA must provision the `nabex_analytics_mcp` login, grant it SELECT only on reviewed aggregate views, and EXECUTE only on the query-budget function. The remote service uses `NABEX_ANALYTICS_MCP_DSN` for both analytics reads and query-budget calls. On each new connection it checks the requested login, session identity, effective role, role attributes, and role memberships before running either operation. Use a direct login with the documented role rather than switching from a broader account. It also requires `NABEX_ANALYTICS_SUBJECT_HMAC_KEY` and a non-empty `NABEX_OAUTH_ALLOWED_CLIENT_IDS` allowlist at startup. No production SQL is applied automatically.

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

The provider evidence staging tables and append-only PostgreSQL persistence function are implemented in migrations 005–007. The route-specific ingestion adapters in `analytics/provider_evidence_pipeline.py` resolve the original debit through a separate read-only ledger connection, then append the immutable provider/task/charge mapping and status observation through the narrowly scoped database function. The async Redis collector in `analytics/provider_evidence_reconciliation.py` reads one exact reliable-state key for the existing routes, or exactly two keys for the isolated Nano Banana 3 route (`astrabot:nb3:submission:<generation_id>` and `astrabot:nb3:provider_usage:<generation_id>`), then delegates to the matching adapter; it does not scan queues or mutate Redis.

The five established reliable worker queues (Wan 3.0, Seedance 2.5, Kling 3.0 KIE, Kling Turbo and Workspace Music) retain terminal reliable state for 30 days after acknowledgement, so a separately operated collector has a bounded recovery window. Nano Banana 3 has a separate prepared Redis evidence route, but its queue worker is hard-disabled by default and is not included among active provider consumers. This is not a permanent source by itself: Redis may still expire the state after 30 days, and the collector is not yet wired to a continuously running scheduler or production worker. The PostgreSQL evidence journal is the durable archive once an ingestion call succeeds. Live ingestion remains disabled until separate read-only ledger and analytics credentials, scheduler ownership, monitoring, retry policy and staging verification are provisioned.


## Provider evidence aggregate view (migration 007; staging only)

The dashboard can read `provider_evidence`, an aggregate-only view grouped by Moscow day, provider, model and latest observed status. It exposes counts only; provider task IDs, internal job IDs and token charge references remain hidden. Missing status observations are reported as `unknown`.

After applying migration 007 in a disposable/staging analytics database, grant the dedicated reader role SELECT on `nabex_analytics.daily_provider_evidence` only. Do not grant it SELECT on `provider_generation_evidence` or `provider_generation_status_events`. Verify this separation with the role/privilege tests before considering any production configuration.


## Bootstrap the empty synthetic staging database

Use an administrative PostgreSQL connection to the separately provisioned staging instance. From the repository root with the analytics dependencies installed, run:

```bash
python -m analytics.staging_bootstrap --database nabex_analytics_mcp_staging_db
```

The command prompts for the staging administrator DSN and a new password for `nabex_analytics_mcp`. Enter them only in the terminal. The bootstrap checks the exact database name and an empty application schema, creates sample rows for five synthetic customers, applies the migrations, and runs the privilege, aggregate, and query-budget checks in one transaction. If a check fails, PostgreSQL rolls back the setup.

For a Render database with external access disabled, run this from a trusted same-region Render administrative environment, or temporarily authorize only the IP of the operator running PostgreSQL over TLS. After verification, configure the MCP service with the database's internal URL and the dedicated login. Keep administrative credentials outside the MCP service.

## Source schema preflight

Before applying analytics SQL in staging, run `analytics/source_schema_preflight.sql` as a DBA or auditor. It reads PostgreSQL catalogs and lists missing source tables, missing columns, and types that require review. Resolve findings before proceeding. The check covers the five existing source tables used by the aggregate views. Migration-owned tables, source data semantics and role privileges are reviewed separately.

## SQL view and reader privilege audit — required staging proof

The reader SQL uses fixed allowlisted SELECT statements against `nabex_analytics` views only. Parameter values are bound separately; metric names are selected from a fixed Python mapping, never interpolated into SQL. Each read runs in a read-only transaction with a five-second statement timeout.

PostgreSQL views normally execute with the view owner's privileges unless created with `security_invoker` (where supported). Therefore the dedicated MCP login's lack of base-table grants is necessary but not, by itself, proof that the view owner is safe. Before staging approval, verify that each view is owned by a dedicated non-login analytics view-owner role with only the required source-table SELECT privileges; verify that no view owner is superuser, table owner, or RLS-bypass role. Audit view definitions and dependencies, PUBLIC grants, schema CREATE, inherited role memberships, and function EXECUTE privileges. The MCP reader must have SELECT only on the individually approved aggregate views and EXECUTE only on `nabex_analytics.consume_query_budget`; it must have no direct SELECT on source or evidence tables and no write privileges.

Migrations 001–009 are preparation artifacts only. The repository and CI tests do not establish that the real database has the expected source schema, owners, grants, RLS policies, or view security semantics. Run the exact privilege audit against a disposable/staging PostgreSQL instance before considering OAuth provider setup complete.


## Executable read-only privilege audit

Run `analytics/sql/010_privilege_audit.sql` against the disposable/staging database as a DBA/audit role. It performs catalog and privilege reads only; it does not create roles, grant privileges, change ownership, or apply migrations. Any finding row is a blocker for review. The audit checks effective table and column privileges in the `public` and `nabex_analytics` schemas, including permissions inherited through PUBLIC. It checks access to the query-budget function and flags other executable analytics functions. The final result lists the relation-level SELECT permission for each expected aggregate view. Review schema USAGE in the findings as well. Run it only after the staging roles and views have been provisioned. The script is diagnostic and does not replace manual review of view definitions, source dependencies, row-level security policies, and role ownership. The DBA must also ensure every SECURITY DEFINER function in the analytics schema (especially `consume_query_budget`) is owned by a dedicated non-login, non-superuser, non-BYPASSRLS role that is not the MCP login and has only the minimum table privileges needed by that function. The audit reports privileged function owners; do not grant the MCP login ownership or membership in the function-owner role.


## OAuth staging configuration

Follow the [WorkOS configuration in the ChatGPT connection checklist](CHATGPT_CONNECTION_CHECKLIST.md#workos-oauth-staging-configuration). The first staging test uses a predefined client with `analytics:read` assigned to that application. Staging acceptance requires a successful ChatGPT OAuth exchange with the exact MCP audience and the required organization and administrator claims.



## Provider usage journal and list-rate estimate (migrations 014 and 016; staging only)

Migration `014_provider_generation_usage_evidence.sql` adds the append-only provider usage journal and the aggregate `daily_provider_usage` view. The journal stores provider-reported native usage (for KIE, `creditsConsumed` in `kie_credit`) linked to the immutable provider-task/charge evidence. It does not expose task IDs, generation IDs, charge references or prompts to the MCP reader.

Migration `016_provider_usage_list_rate_estimate.sql` adds `daily_provider_usage_cost_estimate`, an aggregate-only view used by the `provider_usage` metric. For `provider='kie'` and `usage_unit='kie_credit'`, it calculates `estimated_cost_usd_list_rate = total_usage * 0.005` and exposes the applied `list_rate_usd_per_credit` and `list_rate_snapshot_date` (`2026-12-12`). The $0.005 per-credit rate is the published KIE base/list rate; KIE also documents top-up bonus credits, so this estimate is not an invoice, actual cash cost, bonus-adjusted cost, or RUB value. Other provider units return NULL rather than an invented conversion. The view is granted SELECT to `nabex_analytics_mcp` only; the raw usage journal remains inaccessible to that role.

Before using the updated `provider_usage` metric in staging, apply migrations 014 and 016 in order, then run `010_privilege_audit.sql` and confirm `daily_provider_usage_cost_estimate` is owned by the dedicated non-login view-owner role and is selectable only by the approved MCP reader. Neither migration has been applied by this work.

## Customer cohort thresholds

Migration 011 adds distinct-customer counts to the aggregate views. The remote MCP requires at least five events and five distinct resolved customers for grouped rows. Revenue, payment reconciliation and provider-cost estimates additionally require five events and five distinct customers contributing to each reported monetary amount. The client snapshot exposes only the overall unique-client count. CI covers repeated events by the same customer and ambiguous account mappings.

Before production use, confirm the source identity semantics and coverage in staging. Query budgets and cohort thresholds reduce disclosure opportunities. They provide no formal anonymity guarantee.

## Source-identity mapping review — 2026-12-07

Repository code inspection established the following source-level facts without querying or modifying Supabase:

- `billing_db.py` resolves billing IDs through `resolve_billing_user_id`: a linked Telegram account is mapped to `workspace_accounts.id`, and the balance ledger is queried/written using that canonical billing ID in `bot_balance_ledger.telegram_user_id`. This field is therefore the best available distinct billing-actor key for ledger-derived aggregates, but should be validated against a staging fixture covering linked and unlinked accounts.
- `app/services/free_usage_events.py` writes `user_id`, `telegram_user_id`, and `workspace_account_id` independently and omits null fields. The repository code alone does not prove that these identifiers are always canonicalized or interchangeable. Do not simply COALESCE them and claim exact unique-customer counts until caller semantics and linked-account deduplication are verified.
- The YooKassa refund table stores `payment_id` but no customer identifier. A customer-level cohort for cash refunds would need a reliable join to the originating payment/ledger record; unmatched refunds must fail closed rather than count as identified customers.
- Provider evidence stores provider task, internal job and charge references but not a customer ID. Any customer cohort count must be derived through a validated charge-reference-to-ledger join; missing or ambiguous joins must not be treated as distinct customers.

Staging verification should use the deployed source schema and test linked and unlinked accounts, conflicting identities, refund payment matching and exact provider charge references. The CI fixtures are disposable and use synthetic records.
