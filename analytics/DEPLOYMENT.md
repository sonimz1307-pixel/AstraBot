# NABEX Analytics remote MCP — deployment preparation only

No deployment or database migration is performed by this document.

## Render web service

Create a separate Python web service from branch `feature/nabex-analytics`.
- Root directory: repository root
- Build: `pip install -r analytics/requirements.txt`
- Start: `python -m analytics.remote_mcp`
- Health check: `/healthz` (HTTP 200, process liveness only). This public endpoint returns only a fixed status and does not check database, JWKS, or provider availability. It does not replace authenticated readiness verification.
- Do not reuse AstraBot's ADMIN_TOKEN, Supabase service-role key, or bot secrets.

## Required environment

- `NABEX_OAUTH_ISSUER`: canonical HTTPS issuer URL of an independently operated OAuth authorization server, including its trailing slash (for example, `https://auth.example.com/`). The JWT `iss` claim and authorization-server metadata must match this value exactly. Access tokens must also include a non-empty OAuth client identifier in `client_id` or `azp`; `sub` is not used as a substitute for the client identity.
- `NABEX_OAUTH_RESOURCE`: exact HTTPS MCP resource URL ending in `/mcp`, e.g. `https://<service-host>/mcp`. Use the same URL as the OAuth audience. Omit a trailing slash and query string.
- `NABEX_OAUTH_JWKS`: HTTPS JWKS endpoint belonging to that issuer.
- `NABEX_OAUTH_ALLOWED_CLIENT_IDS`: comma-separated exact OAuth client IDs approved for the administrative ChatGPT connection. The server rejects tokens from every other client, even when the scope is valid.
- `NABEX_OAUTH_REQUIRED_ROLE`: exact administrator role slug that must appear in the signed `roles` claim.
- `NABEX_OAUTH_ALLOWED_ORG_IDS`: comma-separated exact WorkOS organization IDs authorized for NABEX administrative analytics. Empty allowlists fail startup.
- `NABEX_ANALYTICS_MCP_DSN`: dedicated PostgreSQL login for analytics only; never a service-role credential.
- `NABEX_ANALYTICS_SUBJECT_HMAC_KEY`: independent random secret of at least 32 UTF-8 bytes used to pseudonymize the verified OAuth subject for query-budget accounting. Never log or commit it.

Startup checks that the dedicated database DSN and a subject HMAC key of at least 32 UTF-8 bytes are configured. These checks are local. Verify actual database connectivity, role grants and an OAuth exchange separately in staging.

The authorization server must issue RS256 access tokens with exp, iss, aud, sub, and scope containing analytics:read. Register the MCP resource as the token audience. Configure authorization-code + PKCE for ChatGPT clients; never use client secrets embedded in a client. Rotate signing keys with overlapping JWKS publication.

## Important readiness gaps

This service validates JWTs and publishes RFC 9728 protected-resource metadata at `/.well-known/oauth-protected-resource/mcp`. It does not implement an OAuth authorization server, dynamic client registration, or a user consent UI. Those must be supplied by a real OAuth provider and verified against the target ChatGPT MCP client before production.

The remote query layer connects with a dedicated DSN but does not itself create or grant a least-privilege PostgreSQL role. A DBA must provision the `nabex_analytics_mcp` login, grant it SELECT only on reviewed aggregate views, and EXECUTE only on the query-budget function. The remote service uses `NABEX_ANALYTICS_MCP_DSN` for both analytics reads and query-budget calls; it must not fall back to `NABEX_ANALYTICS_DSN` or a general-purpose DSN. It also requires `NABEX_ANALYTICS_SUBJECT_HMAC_KEY` and a non-empty `NABEX_OAUTH_ALLOWED_CLIENT_IDS` allowlist at startup. No production SQL is applied automatically.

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

The provider evidence staging tables and append-only PostgreSQL persistence function are implemented in migrations 005–007. The route-specific ingestion adapters in `analytics/provider_evidence_pipeline.py` resolve the original debit through a separate read-only ledger connection, then append the immutable provider/task/charge mapping and status observation through the narrowly scoped database function. The async Redis collector in `analytics/provider_evidence_reconciliation.py` reads one exact reliable-state key and delegates to those adapters; it does not scan queues or mutate Redis.

The five covered reliable worker queues (Wan 3.0, Seedance 2.5, Kling 3.0 KIE, Kling Turbo and Workspace Music) now retain terminal reliable state for 30 days after acknowledgement, so a separately operated collector has a bounded recovery window. This is not a permanent source by itself: Redis may still expire the state after 30 days, and the collector is not yet wired to a continuously running scheduler or production worker. The PostgreSQL evidence journal is the durable archive once an ingestion call succeeds. Live ingestion remains disabled until separate read-only ledger and analytics credentials, scheduler ownership, monitoring, retry policy and staging verification are provisioned.


## Provider evidence aggregate view (migration 007; staging only)

The dashboard can read `provider_evidence`, an aggregate-only view grouped by Moscow day, provider, model and latest observed status. It exposes counts only; provider task IDs, internal job IDs and token charge references remain hidden. Missing status observations are reported as `unknown`.

After applying migration 007 in a disposable/staging analytics database, grant the dedicated reader role SELECT on `nabex_analytics.daily_provider_evidence` only. Do not grant it SELECT on `provider_generation_evidence` or `provider_generation_status_events`. Verify this separation with the role/privilege tests before considering any production configuration.


## Source schema preflight

Before applying analytics SQL in staging, run `analytics/source_schema_preflight.sql` as a DBA or auditor. It reads PostgreSQL catalogs and lists missing source tables, missing columns, and types that require review. Resolve findings before proceeding. The check covers the five existing source tables used by the aggregate views. Migration-owned tables, source data semantics and role privileges are reviewed separately.

## SQL view and reader privilege audit — required staging proof

The reader SQL uses fixed allowlisted SELECT statements against `nabex_analytics` views only. Parameter values are bound separately; metric names are selected from a fixed Python mapping, never interpolated into SQL. Each read runs in a read-only transaction with a five-second statement timeout.

PostgreSQL views normally execute with the view owner's privileges unless created with `security_invoker` (where supported). Therefore the dedicated MCP login's lack of base-table grants is necessary but not, by itself, proof that the view owner is safe. Before staging approval, verify that each view is owned by a dedicated non-login analytics view-owner role with only the required source-table SELECT privileges; verify that no view owner is superuser, table owner, or RLS-bypass role. Audit view definitions and dependencies, PUBLIC grants, schema CREATE, inherited role memberships, and function EXECUTE privileges. The MCP reader must have SELECT only on the individually approved aggregate views and EXECUTE only on `nabex_analytics.consume_query_budget`; it must have no direct SELECT on source or evidence tables and no write privileges.

Migrations 001–009 are preparation artifacts only. The repository and CI tests do not establish that the real database has the expected source schema, owners, grants, RLS policies, or view security semantics. Run the exact privilege audit against a disposable/staging PostgreSQL instance before considering OAuth provider setup complete.


## Executable read-only privilege audit

Run `analytics/sql/010_privilege_audit.sql` against the disposable/staging database as a DBA/audit role. It performs catalog and privilege reads only; it does not create roles, grant privileges, change ownership, or apply migrations. Any finding row is a blocker for review. The audit checks effective table and column privileges in the `public` and `nabex_analytics` schemas, including permissions inherited through PUBLIC. It checks access to the query-budget function and flags other executable analytics functions. The final result lists the relation-level SELECT permission for each expected aggregate view. Review schema USAGE in the findings as well. Run it only after the staging roles and views have been provisioned. The script is diagnostic and does not replace manual review of view definitions, source dependencies, row-level security policies, and role ownership. The DBA must also ensure every SECURITY DEFINER function in the analytics schema (especially `consume_query_budget`) is owned by a dedicated non-login, non-superuser, non-BYPASSRLS role that is not the MCP login and has only the minimum table privileges needed by that function. The audit reports privileged function owners; do not grant the MCP login ownership or membership in the function-owner role.


## OAuth provider compatibility decision — preparation only

WorkOS AuthKit Connect is the current preferred candidate for the administrative MCP flow, subject to a staging proof and explicit provider selection. Its official MCP guide documents Authorization Code + PKCE S256, OAuth authorization-server metadata, CIMD (enabled in the dashboard), optional DCR, and Resource Indicators that bind the token audience to the exact MCP URL. WorkOS documents that issuer identification lets ChatGPT use the stable CIMD client ID `https://chatgpt.com/oauth/client.json`.

Important authorization detail: WorkOS DCR/CIMD clients cannot receive per-client scopes through the dashboard; WorkOS documents standard OIDC scopes for these clients and environment-wide defaults for additional scopes. Therefore a scope alone is not sufficient to make this administrative-only. The NABEX MCP verifier now additionally requires a configured role slug in the signed JWT `roles` claim. Configure the WorkOS JWT template to emit the user's organization membership roles and set `NABEX_OAUTH_REQUIRED_ROLE` to the exact existing administrator role slug. Tokens without that role are rejected. The actual NABEX administrator identity/role mapping must be confirmed before staging.

The allowlist should contain the stable ChatGPT CIMD client ID above when WorkOS issuer identification is enabled. If the ChatGPT connection uses another client ID in the actual callback mode, verify it from the real authorization exchange before changing the allowlist. Do not allow arbitrary client IDs.

Auth0 remains a viable alternative because its current documentation describes CIMD registration, but its dynamic CIMD registration is marked Early Access in the current vendor material; WorkOS has a dedicated MCP authorization guide with explicit resource-indicator and ChatGPT stable-client guidance. Keycloak remains a self-hosted alternative with more operational responsibility. No provider account, application, or secret has been created.


## WorkOS AuthKit Connect claim and authorization hardening

WorkOS Connect user tokens do not include a roles or permissions claim by default. To use the role gate, configure the environment JWT template to emit `organization_membership.roles` as `roles` (for example, a JSON template containing `"roles": {{ organization_membership.roles }}`). This template applies to the environment's user access tokens. The MCP verifier now requires all of the following: the approved ChatGPT CIMD client ID, the `analytics:read` scope, the exact configured `nabex_admin` role slug, an `org_id` included in `NABEX_OAUTH_ALLOWED_ORG_IDS`, and a non-agent user token. Tokens with `sub_profile=ai_agent`, missing organization membership, or an unapproved organization are rejected.

For AuthKit Connect CIMD/DCR clients, WorkOS documents that per-client scopes cannot be assigned in the dashboard; only standard OIDC scopes are assigned by default. If `analytics:read` is required on these tokens, confirm WorkOS environment-wide default scopes with WorkOS support or use a supported predefined OAuth application/client configuration that can request the custom scope. Do not remove the server-side role and organization checks if scope configuration is unavailable. Before real integration, confirm actual JWT claim names and values from a non-production test authorization; never paste live tokens or secrets into source control or chat.

The exact NABEX organization ID and role slug are not known yet. The repository uses explicit placeholders and fails closed until they are configured. No WorkOS account or application has been created.


## WorkOS Connect compatibility gate — do not configure until resolved

Current WorkOS documentation confirms that Connect user access tokens include `iss`, `aud`, `sub`, `client_id`, `org_id`, and `scope`; custom JWT templates can add `roles` from `organization_membership.roles`. Agent-profile tokens can be rejected using `sub_profile=ai_agent`. The current verifier's role, organization, client and scope checks are aligned to those documented claim names, subject to a real non-production token test.

There is one unresolved provider-level blocker: WorkOS says CIMD/DCR clients cannot be assigned custom scopes per client and receive standard OIDC scopes by default. An additional custom scope such as `analytics:read` requires WorkOS support to configure environment-wide default scopes, or a supported predefined OAuth application with that scope assigned. The MCP server currently requires `analytics:read`; do not weaken that check just to make the flow connect. Before choosing WorkOS, obtain written confirmation that the ChatGPT CIMD client can receive `analytics:read` and that the token endpoint echoes the exact MCP `resource` as `aud`.

OpenAI's current MCP auth requirements also require the authorization server to publish authorization-server metadata with `code_challenge_methods_supported: ["S256"]`, support an accepted CIMD/DCR/pre-registered client method and token endpoint auth method, echo `resource` through the OAuth flow, and return the exact issuer in authorization responses when advertising RFC 9207 issuer identification. The current NABEX service is only a resource server: its RFC 9728 metadata and JWT verifier do not implement these authorization-server endpoints or the login/consent flow.

CI #771 and #772 are green (53/53 each), but there has been no real WorkOS tenant setup, token exchange, ChatGPT callback, staging PostgreSQL provisioning, or deployment. WorkOS remains the preferred candidate, not an approved/operational provider. The next decision gate is confirmation of the custom-scope capability and actual WorkOS role/org claim values.

## Verified WorkOS/OpenAI protocol compatibility (documentation review, 2026-12-07)

The current WorkOS Connect documentation confirms:
- Authorization Code authorization accepts `code_challenge` and `code_challenge_method=S256`.
- The WorkOS OAuth authorization-server metadata advertises `code_challenge_methods_supported: ["S256"]`, a registration endpoint, and token endpoint auth methods including `none`.
- WorkOS returns an `iss` parameter on both successful and error authorization redirects and advertises `authorization_response_iss_parameter_supported: true` in discovery. This permits the stable ChatGPT CIMD client ID `https://chatgpt.com/oauth/client.json`, provided the live issuer/metadata are the exact same value.
- WorkOS Resource Indicators must be configured with the exact MCP resource URL. When configured, WorkOS validates the requested `resource` and issues an `aud` claim matching it; otherwise it may ignore `resource` and use the environment client ID as audience. This exact-audience behavior must be confirmed in a test token.
- WorkOS Connect JWT templates can add `organization_membership.roles` to user tokens as a `roles` array. The template is environment-wide, not per application.
- Agent-profile tokens identify themselves with `sub_profile=ai_agent`.

Consequently, protocol compatibility is promising and the current verifier's intended claim checks have documented counterparts. It is not yet a completed integration: no WorkOS environment, JWT template, resource indicator, custom scope, or ChatGPT authorization exchange has been configured or tested.

The remaining WorkOS-specific blocker is custom scope issuance. The current Connect authorization-server metadata lists only standard OIDC scopes for dynamically registered/CIMD clients. WorkOS says additional permission scopes require support to configure environment-wide defaults. Obtain confirmation that `analytics:read` will be included in the granted user access token for the ChatGPT CIMD client. If WorkOS cannot provide this without weakening the boundary, select a different authorization server rather than removing the server-side scope check.

ChatGPT's stable CIMD URL is valid only when WorkOS discovery advertises issuer identification and WorkOS returns matching `iss` on every authorization response. If this condition is not met in the actual environment, the ChatGPT UI may use a callback-specific CIMD URL instead; update the allowlist only after observing the actual callback/client ID in a controlled test.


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
