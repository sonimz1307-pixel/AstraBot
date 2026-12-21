# Analytics MCP authentication review

Date: 2026-12-18. Read-only source/configuration review; no credentials, secrets, customer rows, payment rows, or database contents were accessed.

## Service configuration observed
- Render service: `nabex-analytics-mcp-staging-niin`
- URL: `https://nabex-analytics-mcp-staging-niin.onrender.com`
- Service is running, Free plan, one instance, Oregon.
- Automatic deploy is disabled; branch is `feature/nabex-analytics`.
- Render network allowlist is `0.0.0.0/0` (public network reachability). This is not itself proof of application-level access.
- Startup command requires a dedicated MCP DSN and validates the DB connection before starting the server.
- Health check is `/healthz`; it intentionally exposes process liveness only and does not check DB/OAuth readiness.

## Source-code controls reviewed
In `analytics/remote_mcp.py`:
- MCP server uses the SDK token verifier and requires `analytics:read`.
- JWT verification pins RS256 and validates issuer, exact audience/resource, expiry, subject, allowlisted OAuth client, organization allowlist, and required administrator role.
- Agent-profile tokens are rejected.
- Token length is capped before JWKS lookup.
- Both tool handlers require the SDK-authenticated `VerifiedAccessToken`; callers cannot supply identity in tool arguments.
- Query budget is consumed against an HMAC fingerprint of the verified subject before any analytics reader call; budget/DB errors fail closed.
- The MCP DB connection requires the dedicated `nabex_analytics_mcp` login, starts a read-only transaction, and rejects privileged/inherited roles.
- Only `get_clients` and `get_metrics` are exposed. Cohort suppression is fail-closed.
- `/healthz` and RFC 9728 protected-resource metadata are intentionally public; they do not return financial records.

## Automated protocol tests present in source
`analytics/tests/test_remote_mcp.py` includes a Streamable HTTP protocol test asserting:
- POST `/mcp` without Authorization returns HTTP 401.
- No analytics reader call occurs on that unauthenticated request.
- Authenticated initialize and tools/list work.
- Only `get_clients` and `get_metrics` are listed.
It also tests wrong issuer/audience/scope/client/org/role, expired tokens, disallowed agent profile, token size, DB role restrictions, cohort suppression, and query-budget denial before reader access.

These are source-level automated tests. This review did not execute them against the live Render service.

## Runtime evidence limitation
Render application logs queried for 2026-12-11 through 2026-12-18 show repeated internal `GET /healthz 200` health checks and no useful `/mcp` request evidence. Render request-log query returned no entries. Therefore the live unauthenticated 401 response and live authorized tool behavior are NOT independently verified by this review. A browser GET is not an adequate Streamable HTTP JSON-RPC POST probe, and no safe HTTP POST client is available in this audit path.

## Decision
- Source-level authentication design: controls present.
- Live unauthenticated rejection: not independently verified here.
- Live authorized tool call: not independently verified here.
- Effective OAuth environment values and token exchange: not inspected.
- Effective database grants: not verified against the running role.
- No evidence of an auth bypass was observed; absence of runtime proof is not proof of failure or success.

Before any staging pilot, run a controlled, non-mutating protocol probe against the staging URL:
1. POST a minimal JSON-RPC `initialize` request to `/mcp` with no Authorization and verify HTTP 401 plus a Bearer challenge.
2. Repeat with a deliberately invalid token and verify denial.
3. Use an already authorized staging ChatGPT connection to list tools and confirm exactly `get_clients` and `get_metrics`; call only an aggregate, non-sensitive metric under the existing query budget.
4. Verify no raw identifiers in the response and inspect only status/route metadata in logs.
Do not place bearer tokens or secrets in chat, logs, or source control. No production access, real-person collection, DB migration, or Supabase change is authorized.
