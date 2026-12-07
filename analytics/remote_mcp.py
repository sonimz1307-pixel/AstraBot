"""OAuth resource server; external authorization server required."""
import os
from urllib.parse import urlsplit
import anyio
import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from analytics.mcp_server import query

SCOPE = "analytics:read"

def https_url(value):
    p = urlsplit(value)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.fragment:
        raise ValueError("HTTPS URL required")
    return value

class Verifier(TokenVerifier):
    def __init__(self, issuer, resource, jwks_url):
        self.issuer = https_url(issuer)
        self.resource = https_url(resource)
        self.keys = jwt.PyJWKClient(https_url(jwks_url), timeout=5)

    def decode(self, token):
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"],
                            issuer=self.issuer, audience=self.resource,
                            options={"require": ["exp", "iss", "aud", "sub"]})
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            return None
        scopes = claims.get("scope", "")
        if not isinstance(scopes, str) or SCOPE not in scopes.split():
            return None
        client = claims.get("client_id") or claims.get("azp")
        if not isinstance(client, str) or not client.strip():
            return None
        return AccessToken(token=token, client_id=client,
                           scopes=scopes.split(), expires_at=int(claims["exp"]))

    async def verify_token(self, token):
        if len(token) > 16384:
            return None
        try:
            return await anyio.to_thread.run_sync(self.decode, token)
        except Exception:
            return None

MINIMUM_COHORT_SIZE = 5

COHORT_COUNT_FIELDS = {
    "payments": "ledger_entries",
    "free_usage": "completed_free_events",
    "payment_reconciliation": "unique_payment_keys",
    "token_refunds": "refund_entries",
    "provider_estimates": "charge_entries",
    "paid_generations": "charge_events",
    "provider_evidence": "task_count",
    "cash_refunds": "succeeded_refund_count",
    "revenue": "ledger_entries",
}

COHORT_REQUIRED_COUNT_FIELDS = {
    "payment_reconciliation": {"deduplicated_recorded_rub": "priced_payment_keys"},
    "provider_estimates": {"estimated_provider_usd": "priced_entries"},
    "revenue": {"recorded_rub": "recorded_amount_entries",
                 "estimated_rub": "estimated_amount_entries"},
}

def suppress_small_cohorts(metric, rows):
    """Fail closed: never return a grouped row with fewer than five events."""
    count_field = COHORT_COUNT_FIELDS.get(metric)
    if count_field is None:
        return rows
    # Provider evidence is additionally grouped by status. Suppress the whole
    # day/provider/model cohort if any status bucket is small, avoiding
    # disclosure by subtracting a visible status count from the cohort total.
    if metric == "provider_evidence":
        cohorts = {}
        for row in rows:
            key = (row.get("day_msk"), row.get("provider"), row.get("model"))
            cohorts.setdefault(key, []).append(row)
        return [
            row
            for cohort in cohorts.values()
            if all(type(item.get(count_field)) is int
                   and item[count_field] >= MINIMUM_COHORT_SIZE
                   for item in cohort)
            for row in cohort
        ]
    visible = []
    for row in rows:
        count = row.get(count_field)
        if type(count) is not int or count < MINIMUM_COHORT_SIZE:
            continue
        required_counts = COHORT_REQUIRED_COUNT_FIELDS.get(metric, {})
        safe = True
        for amount_field, supporting_count_field in required_counts.items():
            if row.get(amount_field) is not None:
                supporting_count = row.get(supporting_count_field)
                if (type(supporting_count) is not int
                        or supporting_count < MINIMUM_COHORT_SIZE):
                    safe = False
                    break
        if safe:
            visible.append(row)
    return visible

CLIENT_TOTAL_FIELDS = ("unique_clients", "telegram_users", "site_accounts", "linked_telegram_ids")

def suppress_small_client_totals(rows):
    """Hide small sub-counts in the administrative client snapshot."""
    safe_rows = []
    for row in rows:
        safe = dict(row)
        for field in CLIENT_TOTAL_FIELDS:
            value = safe.get(field)
            if value is not None and (type(value) is not int or value < MINIMUM_COHORT_SIZE):
                safe.pop(field, None)
        safe_rows.append(safe)
    return safe_rows

def build_server(issuer, resource, verifier, *, reader=query):
    server = FastMCP("NABEX Analytics", stateless_http=True, json_response=True,
                     host="0.0.0.0",
                     transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True,
                         allowed_hosts=[urlsplit(resource).netloc],
                         allowed_origins=["https://" + urlsplit(resource).netloc]),
                     token_verifier=verifier,
                     auth=AuthSettings(issuer_url=https_url(issuer),
                                       resource_server_url=https_url(resource),
                                       required_scopes=[SCOPE], validate_token_resource=False))
    resource_path = urlsplit(https_url(resource)).path.rstrip("/")
    metadata_path = "/.well-known/oauth-protected-resource" + resource_path

    @server.custom_route(metadata_path, methods=["GET"], include_in_schema=False)
    async def protected_resource_metadata(request: Request) -> JSONResponse:
        """RFC 9728 metadata for this exact protected MCP resource."""
        return JSONResponse({
            "resource": resource,
            "authorization_servers": [https_url(issuer)],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [SCOPE],
        }, headers={"Cache-Control": "public, max-age=300"})

    @server.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(request: Request) -> JSONResponse:
        """Process liveness only; never query dependencies or expose secrets."""
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    @server.tool()
    def get_clients() -> list[dict]:
        """Aggregate client counts; no personal identifiers."""
        return suppress_small_client_totals(reader("clients"))
    @server.tool()
    def get_metrics(metric: str, start: str, end: str) -> list[dict]:
        """Aggregate metrics, Moscow dates, end exclusive, maximum 31 days."""
        return suppress_small_cohorts(metric, reader(metric, start, end))
    return server

def main():
    issuer = os.environ["NABEX_OAUTH_ISSUER"]
    resource = os.environ["NABEX_OAUTH_RESOURCE"]
    verifier = Verifier(issuer, resource, os.environ["NABEX_OAUTH_JWKS"])
    build_server(issuer, resource, verifier).run(transport="streamable-http")

if __name__ == "__main__":
    main()
