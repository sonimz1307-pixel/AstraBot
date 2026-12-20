"""Isolated OAuth resource server; no database access."""
import os
import logging
from urllib.parse import urlsplit
import anyio
import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from .timeweb_client import TimewebClient

SCOPE = "infrastructure:read"
logger = logging.getLogger(__name__)

class VerifiedAccessToken(AccessToken):
    subject: str

def https_url(value):
    p = urlsplit(value)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.fragment:
        raise ValueError("HTTPS URL required")
    return value

class Verifier(TokenVerifier):
    def __init__(self, issuer, resource, jwks_url, allowed_client_ids, required_role, allowed_org_ids):
        self.issuer = https_url(issuer)
        self.resource = https_url(resource)
        if not isinstance(allowed_client_ids, (set, frozenset)) or not allowed_client_ids:
            raise ValueError("At least one explicitly allowed OAuth client ID is required")
        if any(not isinstance(client, str) or not client.strip() for client in allowed_client_ids):
            raise ValueError("OAuth client IDs must be non-empty strings")
        self.allowed_client_ids = frozenset(allowed_client_ids)
        if not isinstance(required_role, str) or not required_role.strip():
            raise ValueError("An explicit administrative role is required")
        self.required_role = required_role
        if not isinstance(allowed_org_ids, (set, frozenset)) or not allowed_org_ids:
            raise ValueError("At least one explicitly allowed NABEX organization ID is required")
        if any(not isinstance(org_id, str) or not org_id.strip() for org_id in allowed_org_ids):
            raise ValueError("Allowed organization IDs must be non-empty strings")
        self.allowed_org_ids = frozenset(allowed_org_ids)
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
        if not isinstance(client, str) or client not in self.allowed_client_ids:
            return None
        if claims.get("sub_profile") == "ai_agent":
            return None
        org_id = claims.get("org_id")
        if not isinstance(org_id, str) or org_id not in self.allowed_org_ids:
            return None
        roles = claims.get("roles")
        if (not isinstance(roles, list)
                or any(not isinstance(role, str) for role in roles)
                or self.required_role not in roles):
            if os.environ.get("NABEX_INFRA_LOG_ROLE_DENIALS") == "true":
                logger.warning("Infrastructure MCP OAuth denied: required administrative role missing")
            return None
        return VerifiedAccessToken(token=token, client_id=client,
                                   scopes=scopes.split(), expires_at=int(claims["exp"]),
                                   subject=subject)

    async def verify_token(self, token):
        if len(token) > 16384:
            return None
        try:
            return await anyio.to_thread.run_sync(self.decode, token)
        except Exception:
            return None


def build_server(issuer, resource, verifier):
    parsed = urlsplit(https_url(resource))
    if parsed.path != "/mcp" or parsed.query:
        raise ValueError("Exact /mcp resource required")
    server = FastMCP("NABEX Infrastructure", stateless_http=True,
        json_response=True, host="0.0.0.0",
        port=int(os.environ.get("PORT", "8877")),
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[parsed.netloc],
            allowed_origins=["https://" + parsed.netloc]),
        token_verifier=verifier,
        auth=AuthSettings(issuer_url=https_url(issuer),
            resource_server_url=https_url(resource),
            required_scopes=[SCOPE], validate_token_resource=False))

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(request):
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    def require_identity():
        if not isinstance(get_access_token(), VerifiedAccessToken):
            raise PermissionError("Verified administrative identity required")

    @server.tool()
    async def list_servers() -> list[dict]:
        """Read approved NABEX server statuses."""
        require_identity()
        return await anyio.to_thread.run_sync(lambda: TimewebClient().servers())

    @server.tool()
    async def server_statistics(server_id: int) -> dict:
        """Read approved server metrics for the last hour."""
        require_identity()
        return await anyio.to_thread.run_sync(lambda: TimewebClient().statistics(server_id))

    return server

def main():
    def values(name):
        return {v.strip() for v in os.environ[name].split(",") if v.strip()}
    issuer = os.environ["NABEX_INFRA_OAUTH_ISSUER"]
    resource = os.environ["NABEX_INFRA_OAUTH_RESOURCE"]
    verifier = Verifier(issuer, resource, os.environ["NABEX_INFRA_OAUTH_JWKS"],
        values("NABEX_INFRA_OAUTH_ALLOWED_CLIENT_IDS"),
        os.environ["NABEX_INFRA_OAUTH_REQUIRED_ROLE"],
        values("NABEX_INFRA_OAUTH_ALLOWED_ORG_IDS"))
    build_server(issuer, resource, verifier).run(transport="streamable-http")

if __name__ == "__main__":
    main()
