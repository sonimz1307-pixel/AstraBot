"""OAuth resource server; external authorization server required."""
import os
from urllib.parse import urlsplit
import anyio
import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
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
        scopes = claims.get("scope", "")
        if not isinstance(scopes, str) or SCOPE not in scopes.split():
            return None
        client = claims.get("client_id") or claims.get("azp") or claims["sub"]
        if not isinstance(client, str) or not client:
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

def build_server(issuer, resource, verifier, *, reader=query):
    server = FastMCP("NABEX Analytics", stateless_http=True, json_response=True,
                     host="127.0.0.1",
                     transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True,
                         allowed_hosts=[urlsplit(resource).netloc],
                         allowed_origins=["https://" + urlsplit(resource).netloc]),
                     token_verifier=verifier,
                     auth=AuthSettings(issuer_url=https_url(issuer),
                                       resource_server_url=https_url(resource),
                                       required_scopes=[SCOPE], validate_token_resource=False))
    @server.tool()
    def get_clients() -> list[dict]:
        """Aggregate client counts; no personal identifiers."""
        return reader("clients")
    @server.tool()
    def get_metrics(metric: str, start: str, end: str) -> list[dict]:
        """Aggregate metrics, Moscow dates, end exclusive, maximum 31 days."""
        return reader(metric, start, end)
    return server

def main():
    issuer = os.environ["NABEX_OAUTH_ISSUER"]
    resource = os.environ["NABEX_OAUTH_RESOURCE"]
    verifier = Verifier(issuer, resource, os.environ["NABEX_OAUTH_JWKS"])
    build_server(issuer, resource, verifier).run(transport="streamable-http")

if __name__ == "__main__":
    main()
