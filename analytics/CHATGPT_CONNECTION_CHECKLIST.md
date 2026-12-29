# NABEX → ChatGPT connection checklist

Status: isolated staging verification completed 2026-12-08; production access remains disabled. This document does not authorize or perform production database changes or deployment. The dated sections below are historical preparation notes; see [STAGING_VERIFICATION_2026-12-08.md](STAGING_VERIFICATION_2026-12-08.md) for the current staging state.

## 0. Approved access boundary

Approved scope: ChatGPT is an administrative analytics assistant for NABEX only. It is not a customer-facing assistant and must not receive per-customer account access.

- Return only aggregate administrative metrics and totals.
- Do not expose customer names, email addresses, account IDs, individual histories, prompts, generated content, or other customer-level records.
- Do not expose raw payment credentials, provider references, bank details, or raw payment evidence.
- Do not offer customer-specific lookup, support, or account-management tools.
- Do not expose write, refund, balance adjustment, tariff, model-management, or arbitrary SQL tools.
- Keep the OAuth audience/resource and scope restricted to the dedicated NABEX administrative analytics MCP service. The scope `analytics:read` must not be reused for customer-facing APIs.
- Enforce aggregation and field minimization in the server/database query layer, not merely in prompt instructions.

If an aggregate could reveal an individual customer (for example, a very small cohort), suppress or coarsen it before returning results. The remote MCP response layer now applies a fail-closed minimum cohort size of five to grouped metric rows: rows with missing, non-integer, boolean, or fewer-than-five count fields are omitted. The client-total snapshot returns only the overall unique-client count when it is a valid integer of at least five; component counts are omitted entirely to prevent complementary disclosure. For monetary sub-totals and visible sub-counts, suppression checks the count of records and distinct customers contributing to each subgroup; unsupported or small sub-count fields are omitted. Migration 013 adds support counts for duplicate/conflicting/unresolved payment subgroups and unknown revenue amounts. Provider task evidence is stricter: if any status bucket within a day/provider/model cohort has fewer than five tasks, the entire cohort is suppressed to prevent complementary disclosure across statuses. Review every metric/tool output for re-identification risk before enabling production access. **Production blocker remains:** known count, amount, and visible subgroup contributors now have explicit support counts and regression tests. A full review of every output column and possible cross-metric inference path is still required before production access. CI does not prove resistance to all inference attacks.

## 1. Current implementation boundary

The existing isolated staging MCP service is deployed at `https://nabex-analytics-mcp-staging-niin.onrender.com/mcp` from `feature/nabex-analytics-core-isolated-v2` (PR #80 branch); automatic deployment is disabled. It is not running the current PR #104 head (`feature/nabex-analytics-clean-v1`). The ChatGPT plugin `NABEX Analytics Staging` was connected through WorkOS staging OAuth on 2026-12-08.

It exposes two aggregate read tools:

- `get_clients`
- `get_metrics`

The server validates access tokens, including an explicit allowlist of OAuth client IDs, and publishes OAuth Protected Resource Metadata. It is a resource server, not an authorization server. The production PostgreSQL reader login, production OAuth configuration, and production MCP service are not provisioned. The staging service uses synthetic data only.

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

For a confidential predefined client, enter the secret only in the authenticated OAuth connection setup. Keep it out of chat messages, public clients, manifests, source control, and MCP service environment variables.

## 3. ChatGPT-specific OAuth interoperability requirements

The resource-server JWT checks alone do not complete the ChatGPT OAuth flow. Before calling the integration ready, the external authorization server must expose valid OAuth authorization-server metadata and support the exact client registration mode selected for ChatGPT.

Verify all of the following against current OpenAI/MCP requirements:

- Authorization Code grant with PKCE and `code_challenge_methods_supported` including `S256`.
- Authorization and token endpoints advertised in issuer metadata.
- The OAuth `resource` parameter is accepted and preserved through authorization and token exchange; the issued access token's `aud` must identify the exact MCP resource.
- A supported ChatGPT client registration path: Client ID Metadata Documents (CIMD), Dynamic Client Registration (DCR), or a predefined client with the exact callback URI shown by the ChatGPT connection flow.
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
| `NABEX_OAUTH_ALLOWED_CLIENT_IDS` | Exact registered OAuth client ID for the approved ChatGPT connection |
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

The deployment preparation in `analytics/DEPLOYMENT.md` describes the existing separate Python web service on `feature/nabex-analytics-core-isolated-v2` (PR #80 branch); it does not deploy PR #104:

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

Until then, current implementation work remains limited to `feature/nabex-analytics-clean-v1`; no main-branch changes, Supabase changes, Render changes, deployment, or live payment/generation tests are authorized.


## WorkOS OAuth staging configuration

Use one predefined WorkOS Connect OAuth application for the first administrative ChatGPT staging test. WorkOS lets dashboard-created OAuth applications receive explicitly assigned permissions as scopes. CIMD/DCR clients use standard OIDC scopes by default and require a support-managed environment default for additional scopes.

1. After approval, create the OAuth application in an isolated WorkOS staging environment. Register the exact callback URI shown for that ChatGPT connection.
2. Assign `analytics:read` to that application. Configure the exact staging HTTPS `/mcp` URL as a WorkOS Resource Indicator. The manually registered client must send the explicit `resource` parameter because WorkOS's default indicator applies only to automatically registered clients.
3. Configure the ChatGPT OAuth connection with the registered client ID and the matching token endpoint authentication method. For an OpenAI plugin manifest using a confidential WorkOS client, the authentication configuration is:

   ```json
   {
     "type": "oauth",
     "client": {
       "mode": "provided",
       "clientId": "REPLACE_WITH_STAGING_WORKOS_CLIENT_ID",
       "tokenEndpointAuthMethod": "client_secret_post"
     },
     "baseScopes": ["analytics:read"]
   }
   ```

   Use the connection setup's secret field for the client secret. Put the exact registered client ID in `NABEX_OAUTH_ALLOWED_CLIENT_IDS`.
4. Configure the isolated WorkOS JWT template to emit `organization_membership.roles` as `roles`. Set the exact admin role slug and the staging organization ID in `NABEX_OAUTH_REQUIRED_ROLE` and `NABEX_OAUTH_ALLOWED_ORG_IDS`. Match `NABEX_OAUTH_ISSUER` to discovery and the token's `iss`, preserving its trailing-slash convention.
5. Verify the actual authorization-code and PKCE exchange. Check the granted `analytics:read` scope, the exact resource URL in `aud`, and the expected `client_id`, `org_id` and admin role. Check access with an admin and denial with a non-admin test account. Inspect claim values in staging without copying raw bearer tokens.

With the staging service and OAuth provider accessible, run `python -m analytics.oauth_preflight` from the repository root using the staging values of `NABEX_OAUTH_ISSUER`, `NABEX_OAUTH_RESOURCE`, and `NABEX_OAUTH_JWKS`. This checks public HTTPS metadata and the configured RS256 keys. Use the actual exchange in step 5 to verify the client callback, granted scope, audience, and admin claims.

References:
- [WorkOS client scopes and role claims](https://workos.com/docs/authkit/connect/token-claims)
- [WorkOS resource indicators](https://workos.com/docs/authkit/mcp)
- [WorkOS token endpoint](https://workos.com/docs/reference/workos-connect/token)
- [OpenAI OAuth manifest fields](https://developers.openai.com/plugins/build/plugins)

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
