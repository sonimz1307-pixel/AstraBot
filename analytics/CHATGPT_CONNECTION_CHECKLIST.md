# NABEX → ChatGPT connection checklist

Status: preparation only. This document does not create an OAuth application, database role, Render service, migration, or deployment.

## 0. Approved access boundary

Approved scope: ChatGPT is an administrative analytics assistant for NABEX only. It is not a customer-facing assistant and must not receive per-customer account access.

- Return only aggregate administrative metrics and totals.
- Do not expose customer names, email addresses, account IDs, individual histories, prompts, generated content, or other customer-level records.
- Do not expose raw payment credentials, provider references, bank details, or raw payment evidence.
- Do not offer customer-specific lookup, support, or account-management tools.
- Do not expose write, refund, balance adjustment, tariff, model-management, or arbitrary SQL tools.
- Keep the OAuth audience/resource and scope restricted to the dedicated NABEX administrative analytics MCP service. The scope `analytics:read` must not be reused for customer-facing APIs.
- Enforce aggregation and field minimization in the server/database query layer, not merely in prompt instructions.

If an aggregate could reveal an individual customer (for example, a very small cohort), suppress or coarsen it before returning results. The remote MCP response layer now applies a fail-closed minimum cohort size of five to grouped metric rows: rows with missing, non-integer, boolean, or fewer-than-five count fields are omitted. The client-total snapshot returns only the overall unique-client count when it is a valid integer of at least five; component counts are omitted entirely to prevent complementary disclosure. For monetary sub-totals, suppression also checks the count of records contributing to each non-null amount (for example, priced provider estimates and recorded/estimated revenue), not just the broader event count. Provider task evidence is stricter: if any status bucket within a day/provider/model cohort has fewer than five tasks, the entire cohort is suppressed to prevent complementary disclosure across statuses. Review every metric/tool output for re-identification risk before enabling production access. **Production blocker remains:** the response-layer suppression and tests cover known count and amount contributors, but the SQL views have not yet been comprehensively audited for every count, subtotal, and complementary-disclosure path. CI does not prove resistance to all inference attacks. Complete a metric-by-metric SQL output inventory and test before production access.

## 1. Current implementation boundary

The remote MCP prototype is on `feature/nabex-analytics` and exposes two aggregate read tools:

- `get_clients`
- `get_metrics`

The server validates access tokens, including an explicit allowlist of OAuth client IDs, and publishes OAuth Protected Resource Metadata. It is a resource server, not an authorization server. The following are not yet provisioned: public HTTPS hosting, external OAuth authorization server/client registration, and the production PostgreSQL reader login.

## 2. External OAuth provider requirements

Before selecting/configuring a provider, confirm it supports all of the following:

- OAuth 2.0 Authorization Code flow with PKCE (S256).
- Issuer metadata and a public HTTPS JWKS endpoint.
- RS256-signed access tokens.
- Exact `iss` matching `NABEX_OAUTH_ISSUER`.
- `aud` matching the exact MCP resource URL in `NABEX_OAUTH_RESOURCE`.
- `exp`, non-empty `sub`, and non-empty `client_id` or `azp`.
- A `scope` claim containing `analytics:read`.
- Signing-key rotation with an overlap period so cached keys can refresh safely.

Do not place a client secret in ChatGPT or any public client. Confirm that the provider and ChatGPT client support the required authorization flow and any required client registration before configuring production.

## 3. ChatGPT-specific OAuth interoperability requirements

The resource-server JWT checks alone do not complete the ChatGPT OAuth flow. Before calling the integration ready, the external authorization server must expose valid OAuth authorization-server metadata and support the exact client registration mode selected for ChatGPT.

Verify all of the following against current OpenAI/MCP requirements:

- Authorization Code grant with PKCE and `code_challenge_methods_supported` including `S256`.
- Authorization and token endpoints advertised in issuer metadata.
- The OAuth `resource` parameter is accepted and preserved through authorization and token exchange; the issued access token's `aud` must identify the exact MCP resource.
- A supported ChatGPT client identification/registration path: Client ID Metadata Documents (CIMD), Dynamic Client Registration (DCR), or a predefined client with the correct redirect URI. Do not assume a static client secret can be embedded in ChatGPT.
- Token endpoint authentication methods in metadata must match the selected registration mode. For public-client CIMD, confirm support for `none`; if using `private_key_jwt`, validate the client's signed assertion against the published CIMD JWKS.
- Refresh-token issuance and rotation must be tested. For OpenID Connect providers, advertise and issue `offline_access` (or the provider's documented equivalent) when required for persistent connections. Confirm refresh tokens are stored and rotated securely by the provider.
- The protected-resource metadata's `authorization_servers` value must exactly match the canonical issuer. The issuer metadata must be discoverable at the appropriate well-known endpoint and must match the token `iss`.
- Complete a real end-to-end authorization and tool-discovery test using ChatGPT's actual callback/registration details before production approval.

The MCP prototype currently publishes protected-resource metadata and validates incoming JWTs. It does not itself implement the authorization server, authorization UI, token endpoint, refresh-token lifecycle, CIMD, or DCR. These capabilities must come from the selected external provider and be verified end to end; do not treat the current CI suite as proof that OAuth login from ChatGPT works.

OpenAI references:
- Custom MCP server authentication: https://developers.openai.com/plugins/build/auth
- ChatGPT custom MCP connection guide: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt

## 4. Environment variable mapping

Configure these only in the dedicated service's secret/environment settings, never in source control:

| Variable | Required value |
|---|---|
| `NABEX_OAUTH_ISSUER` | Canonical HTTPS issuer URL, exact trailing-slash convention included |
| `NABEX_OAUTH_RESOURCE` | Exact public MCP URL, including `/mcp` |
| `NABEX_OAUTH_JWKS` | HTTPS JWKS URL belonging to that issuer |
| `NABEX_OAUTH_ALLOWED_CLIENT_IDS` | Exact approved ChatGPT CIMD client ID(s); reject all others |
| `NABEX_OAUTH_REQUIRED_ROLE` | Exact administrator role slug emitted in the signed `roles` claim |
| `NABEX_OAUTH_ALLOWED_ORG_IDS` | Exact WorkOS organization ID(s) authorized for NABEX analytics |
| `NABEX_ANALYTICS_MCP_DSN` | Dedicated `nabex_analytics_mcp` PostgreSQL login DSN with TLS |
| `NABEX_ANALYTICS_SUBJECT_HMAC_KEY` | Dedicated random secret, at least 32 UTF-8 bytes; never commit or log it |

Example placeholders are in `analytics/render.env.example`. The allowlist must contain only the client ID registered for the approved administrative ChatGPT connection; do not allow arbitrary clients that happen to obtain `analytics:read`. Do not copy placeholder domains or credentials into production.

Never reuse `ADMIN_TOKEN`, Supabase service-role credentials, bot credentials, or an unrestricted PostgreSQL account.

## 5. PostgreSQL reader provisioning — DBA action, not performed

Provision a dedicated login outside the application migration:

- `LOGIN`, `NOINHERIT`, `NOSUPERUSER`, `NOBYPASSRLS`.
- Not an owner of source tables, schemas, views, or functions.
- No membership in privileged roles and no PUBLIC grants that broaden access.
- Grant only schema `USAGE` and `SELECT` on each individually reviewed aggregate view required by the MCP query layer.
- No raw financial/customer table access and no INSERT, UPDATE, DELETE, TRUNCATE, CREATE, or role-management privileges.
- Audit table, schema, sequence, function, inherited-role and PUBLIC privileges.
- Test denied access using the actual provisioned role in a disposable/staging database before considering production.

Do not apply the SQL migrations to Supabase or production under the current project restrictions. The repository's test role and CI results do not prove that a production role exists or has these grants.

## 6. Separate service hosting — not performed

The deployment preparation in `analytics/DEPLOYMENT.md` describes a separate Python web service on `feature/nabex-analytics`:

- Build: `pip install -r analytics/requirements.txt`
- Start: `python -m analytics.remote_mcp`
- Liveness endpoint: `/healthz`

`/healthz` proves process liveness only; it does not prove database or OAuth readiness. Do not create or deploy the service until separately approved. Use HTTPS and a dedicated service identity. Do not attach unrelated AstraBot secrets.

## 6B. Current CI follow-up

The client snapshot response was tightened to return only the overall unique-client count. The PostgreSQL query-budget regression was corrected in commit `f611f62`. Later automated runs CI #771 (commit `79335b3`) and CI #772 (commit `e2995f0`) completed successfully with 53/53 checks each. These CI results validate the repository test suite only; they do not prove a real WorkOS authorization exchange or staging database privileges.

## 6D. MCP query-budget enforcement integration

The Streamable HTTP MCP tool handlers obtain the verified subject from the SDK authentication context, represented by a typed `VerifiedAccessToken`. They HMAC-SHA256 the subject with `NABEX_ANALYTICS_SUBJECT_HMAC_KEY` and call the prepared PostgreSQL `consume_query_budget` function before reading analytics. The budget consumer is injectable for isolated tests; production defaults to a dedicated PostgreSQL connection. Missing secret, database errors, missing function, or insufficient permissions fail closed. A denied budget check prevents the analytics reader from running.

Required environment variable (dedicated secret, at least 32 UTF-8 bytes): `NABEX_ANALYTICS_SUBJECT_HMAC_KEY`. Never use the raw OAuth subject as a DB key or accept identity in tool arguments.

This wiring is not operational until migration 009 is manually applied to a dedicated staging database, the MCP DB role is granted EXECUTE, the secret is configured in a non-production environment, and PostgreSQL integration tests verify persistence/concurrency. Production remains disabled.

## 6C. Prepared persistent query-budget migration

A staging-only SQL migration is prepared at `analytics/sql/009_query_access_budget.sql`, with offline migration safety tests at `analytics/tests/test_query_access_budget_migration.py`.

The migration records a 32-byte subject fingerprint, metric, and half-open date interval; serializes concurrent requests per fingerprint with a transaction advisory lock; rejects overlapping date ranges across all date-based metrics within 24 hours; permits a client snapshot only once per 24 hours; caps a subject at 20 accepted requests per rolling 24 hours; and prunes records older than 30 days.

Important limitations and required follow-up:

- This migration is not applied to any database.
- The MCP request handler is wired to obtain the verified OAuth subject from SDK auth context and HMAC-SHA256 it with the dedicated secret; it does not accept identity in tool arguments.
- Provision the dedicated application role and grant EXECUTE only after DBA review in an isolated staging database.
- CI includes PostgreSQL integration tests for concurrent calls, cross-metric overlap rejection, client snapshot repetition, daily limits, and role permissions in disposable infrastructure. Staging provisioning and runtime verification remain outstanding.
- The budget is a conservative anti-differencing control, not formal differential privacy or a proof against all inference attacks. Review related dimensions, totals, and complementary-disclosure paths.

## 6A. Query differencing and repeated-report privacy — implemented control; staging proof required

The MCP accepts date ranges of 1–31 days and returns daily aggregates. A per-row minimum cohort threshold alone does not prevent an authorized caller from comparing overlapping windows or combining related totals.

A persistent PostgreSQL query-budget control is now implemented in migration 009 and wired into both remote MCP tools. It HMAC-pseudonymizes the verified OAuth subject, serializes concurrent requests per subject, rejects overlapping date ranges across date-based metrics for 24 hours, permits a client snapshot only once per 24 hours, caps accepted requests at 20 per rolling 24 hours, and prunes records older than 30 days. The tool handler fails closed if the budget function or database is unavailable; a denied budget check prevents the analytics reader from running.

Automated tests cover overlapping periods, cross-metric overlap, concurrent calls, snapshot repetition, rolling limits, and denial before data access. This is a conservative anti-differencing control, not formal differential privacy or a proof against every inference attack.

Remaining staging proof:
- Apply migration 009 only to a disposable/staging analytics database after role-owner review.
- Provision the dedicated MCP login and grant only EXECUTE on the budget function plus SELECT on individually approved aggregate views.
- Run the PostgreSQL integration and privilege-audit scripts using the actual staging roles.
- Verify all service instances share the same persistent budget table and that backups, retention, and reset procedures cannot be abused to bypass it.
- Review complementary suppression and cross-metric relationships before enabling any additional dimensions or metrics.

Do not enable production access until the staging proof is complete. CI passing validates repository tests; it does not prove the real database grants or eliminate all inference risk.

## 7. Pre-connection verification

Before entering the MCP URL in ChatGPT, verify in staging:

1. OAuth discovery metadata and protected-resource metadata return the expected issuer/resource.
2. Authorization Code + PKCE completes with the selected ChatGPT client.
3. A valid token with `analytics:read` is accepted.
4. Missing/incorrect scope, issuer, audience, expiry, signature, subject, and client identity are rejected.
5. The MCP tool listing contains only `get_clients` and `get_metrics`.
6. The actual PostgreSQL reader can query only approved aggregate views.
7. Raw-table reads and every write operation are denied.
8. No customer-level identifiers or raw payment/provider references leak through tool results.
9. Logs do not contain bearer tokens, DSNs, or secret values.

## 8. Financial data limitations

The current prototype is not a booked financial statement. Payment intents, ledger entries, tariff-based provider-cost estimates, token refunds, cash refunds, provider invoices, YooKassa fees, taxes, and operating expenses are distinct evidence classes. Missing evidence must remain unknown, not be treated as zero.

Real YooKassa and bank statement import/reconciliation remains postponed until the source files are supplied. Do not mark financial reconciliation complete before matching real source records.

## 9. Approval gates

The following require explicit approval before execution:

- Selecting/registering an external OAuth provider application.
- Creating the production PostgreSQL login or applying production grants.
- Creating/configuring a Render service or adding production environment variables.
- Applying migrations to any shared or production database.
- Deploying or enabling the remote MCP endpoint.
- Connecting ChatGPT to the production endpoint.

Until then, work remains limited to `feature/nabex-analytics`; no main-branch changes, Supabase changes, Render changes, deployment, or live payment/generation tests are authorized.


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


## Metric-level privacy gate — fail-closed behavior

The remote MCP response sanitizer now returns no rows for any metric that has not been explicitly added to `COHORT_COUNT_FIELDS`. An automated parity test requires every metric exposed by `analytics.mcp_server.METRICS` to have a cohort suppression rule. This prevents a future metric from silently bypassing the minimum cohort threshold when the metric allowlist is expanded. Existing amount-bearing metrics also retain per-amount supporting-count checks where applicable. This is a defense-in-depth control, not a proof against all inference attacks; before production, review the exact output columns and grouping dimensions for each SQL view, including small-cohort and complementary-disclosure paths.


## Important privacy limitation: event threshold is not a distinct-customer cohort

The current `suppress_small_cohorts` implementation checks event/count columns such as `ledger_entries`, `charge_events`, and `task_count`. A threshold of five therefore means five records/events, not five distinct customers. Multiple events may belong to one customer. The `client_totals` snapshot separately suppresses component counts and returns only the overall total, but that does not convert other event aggregates into k-anonymous customer cohorts.

Do not describe the current threshold as customer-level anonymization or claim that all small customer groups are protected. Before production access, inspect the actual source schema and approved grouping dimensions, establish a privacy-safe distinct-customer counting strategy for each exposed metric (without returning customer IDs), and add adversarial PostgreSQL tests where one customer generates five or more events. If reliable distinct-customer counts cannot be obtained without exposing identifiers or changing source data, keep the affected metric disabled or report it only at a coarser period/model level after privacy review. Query-overlap budgets remain a separate defense against repeated-query differencing; they do not solve the event-vs-customer distinction.


## Source-identity mapping review — 2026-12-07

Repository code inspection established the following source-level facts without querying or modifying Supabase:

- `billing_db.py` resolves billing IDs through `resolve_billing_user_id`: a linked Telegram account is mapped to `workspace_accounts.id`, and the balance ledger is queried/written using that canonical billing ID in `bot_balance_ledger.telegram_user_id`. This field is therefore the best available distinct billing-actor key for ledger-derived aggregates, but should be validated against a staging fixture covering linked and unlinked accounts.
- `app/services/free_usage_events.py` writes `user_id`, `telegram_user_id`, and `workspace_account_id` independently and omits null fields. The repository code alone does not prove that these identifiers are always canonicalized or interchangeable. Do not simply COALESCE them and claim exact unique-customer counts until caller semantics and linked-account deduplication are verified.
- The YooKassa refund table stores `payment_id` but no customer identifier. A customer-level cohort for cash refunds would need a reliable join to the originating payment/ledger record; unmatched refunds must fail closed rather than count as identified customers.
- Provider evidence stores provider task, internal job and charge references but not a customer ID. Any customer cohort count must be derived through a validated charge-reference-to-ledger join; missing or ambiguous joins must not be treated as distinct customers.

Next implementation gate: on disposable staging data, construct fixtures for (a) one canonical account with multiple ledger events, (b) linked Telegram/site identities, (c) free-usage rows with each combination of identity fields, (d) refunds with matched and unmatched payment references, and (e) provider evidence with missing/duplicate charge references. Then add a distinct-customer count to each aggregate view and make the MCP sanitizer require both event count >= 5 and distinct-customer count >= 5. Until that is implemented and tested, the event-count threshold remains a volume guard only; customer-level cohort protection is not complete.


## Remote MCP fail-closed cohort gate — 2026-12-07

The remote MCP sanitizer now requires both:
- the existing per-row event/payment/task threshold; and
- an integer `distinct_customers` value of at least five.

Missing, malformed, boolean, or sub-five customer counts suppress the row. Provider evidence requires the customer threshold for every status bucket in the day/provider/model cohort. Tests cover missing and small customer counts.

Important consequence: the current SQL views do not yet emit validated `distinct_customers` values, so grouped metrics are intentionally suppressed by remote MCP until source-specific identity joins and PostgreSQL integration fixtures are implemented and reviewed. The current client snapshot remains a separate total-only result. This is a deliberate safety gate, not a completed customer-cohort implementation.
