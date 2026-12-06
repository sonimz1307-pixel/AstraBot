# NABEX → ChatGPT connection checklist

Status: preparation only. This document does not create an OAuth application, database role, Render service, migration, or deployment.

## 1. Current implementation boundary

The remote MCP prototype is on `feature/nabex-analytics` and exposes two aggregate read tools:

- `get_clients`
- `get_metrics`

The server validates access tokens and publishes OAuth Protected Resource Metadata. It is a resource server, not an authorization server. The following are not yet provisioned: public HTTPS hosting, external OAuth authorization server/client registration, and the production PostgreSQL reader login.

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

## 3. Environment variable mapping

Configure these only in the dedicated service's secret/environment settings, never in source control:

| Variable | Required value |
|---|---|
| `NABEX_OAUTH_ISSUER` | Canonical HTTPS issuer URL, exact trailing-slash convention included |
| `NABEX_OAUTH_RESOURCE` | Exact public MCP URL, including `/mcp` |
| `NABEX_OAUTH_JWKS` | HTTPS JWKS URL belonging to that issuer |
| `NABEX_ANALYTICS_DSN` | Dedicated PostgreSQL reader login DSN with TLS |

Example placeholders are in `analytics/render.env.example`. Do not copy placeholder domains or credentials into production.

Never reuse `ADMIN_TOKEN`, Supabase service-role credentials, bot credentials, or an unrestricted PostgreSQL account.

## 4. PostgreSQL reader provisioning — DBA action, not performed

Provision a dedicated login outside the application migration:

- `LOGIN`, `NOINHERIT`, `NOSUPERUSER`, `NOBYPASSRLS`.
- Not an owner of source tables, schemas, views, or functions.
- No membership in privileged roles and no PUBLIC grants that broaden access.
- Grant only schema `USAGE` and `SELECT` on each individually reviewed aggregate view required by the MCP query layer.
- No raw financial/customer table access and no INSERT, UPDATE, DELETE, TRUNCATE, CREATE, or role-management privileges.
- Audit table, schema, sequence, function, inherited-role and PUBLIC privileges.
- Test denied access using the actual provisioned role in a disposable/staging database before considering production.

Do not apply the SQL migrations to Supabase or production under the current project restrictions. The repository's test role and CI results do not prove that a production role exists or has these grants.

## 5. Separate service hosting — not performed

The deployment preparation in `analytics/DEPLOYMENT.md` describes a separate Python web service on `feature/nabex-analytics`:

- Build: `pip install -r analytics/requirements.txt`
- Start: `python -m analytics.remote_mcp`
- Liveness endpoint: `/healthz`

`/healthz` proves process liveness only; it does not prove database or OAuth readiness. Do not create or deploy the service until separately approved. Use HTTPS and a dedicated service identity. Do not attach unrelated AstraBot secrets.

## 6. Pre-connection verification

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

## 7. Financial data limitations

The current prototype is not a booked financial statement. Payment intents, ledger entries, tariff-based provider-cost estimates, token refunds, cash refunds, provider invoices, YooKassa fees, taxes, and operating expenses are distinct evidence classes. Missing evidence must remain unknown, not be treated as zero.

Real YooKassa and bank statement import/reconciliation remains postponed until the source files are supplied. Do not mark financial reconciliation complete before matching real source records.

## 8. Approval gates

The following require explicit approval before execution:

- Selecting/registering an external OAuth provider application.
- Creating the production PostgreSQL login or applying production grants.
- Creating/configuring a Render service or adding production environment variables.
- Applying migrations to any shared or production database.
- Deploying or enabling the remote MCP endpoint.
- Connecting ChatGPT to the production endpoint.

Until then, work remains limited to `feature/nabex-analytics`; no main-branch changes, Supabase changes, Render changes, deployment, or live payment/generation tests are authorized.
