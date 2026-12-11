"""MCP adapter; an OAuth verifier must be provided by the deployment integration."""
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.routes import build_resource_metadata_url, create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl

from .tool_boundary import FrontendTools, Principal


def build_server(tools: FrontendTools, verifier, issuer: str, resource: str):
    if verifier is None or not issuer.startswith("https://") or not resource.startswith("https://"):
        raise ValueError("verified HTTPS OAuth configuration required")
    canonical_issuer = issuer.rstrip("/") + "/"
    server = FastMCP(
        "NABEX Frontend Manager",
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(canonical_issuer),
            resource_server_url=AnyHttpUrl(resource),
            # Read is the baseline requirement. Write remains optional and is checked
            # by the individual staging tool, so read-only clients still work.
            required_scopes=["frontend:read"],
        ),
        stateless_http=True,
        json_response=True,
    )

    def principal():
        token = get_access_token()
        if token is None:
            raise PermissionError("authentication required")
        return Principal(token.client_id, frozenset(token.scopes))

    @server.tool()
    def list_frontend_files() -> list[str]:
        """List permitted staging filenames."""
        return tools.list_files(principal())

    @server.tool()
    def read_frontend_file(name: str) -> dict:
        """Read an allowed staging file and its SHA-256 digest."""
        return tools.read_file(principal(), name)

    @server.tool()
    def preview_frontend_file(name: str, content: str, expected_sha256: str) -> dict:
        """Compare a proposed staging replacement without writing any files."""
        return tools.preview_file(principal(), name, content, expected_sha256)

    @server.tool()
    def stage_frontend_file(name: str, content: str, expected_sha256: str) -> dict:
        """Replace an allowed staging file only if its previous digest matches."""
        return tools.stage_file(principal(), name, content, expected_sha256)

    return server


def build_streamable_http_app(server: FastMCP, issuer: str, resource: str):
    """Build the HTTP app while advertising optional write scope in RFC 9728 metadata."""
    app = server.streamable_http_app()
    resource_url = AnyHttpUrl(resource)
    issuer_url = AnyHttpUrl(issuer.rstrip("/") + "/")
    metadata_path = urlsplit(str(build_resource_metadata_url(resource_url))).path

    # FastMCP ties scopes_supported to required_scopes. Replace only the public
    # metadata route so clients can request optional frontend:write; middleware
    # still requires frontend:read and each write tool independently checks write.
    app.router.routes = [
        route for route in app.router.routes
        if getattr(route, "path", None) != metadata_path
    ]
    app.router.routes.extend(
        create_protected_resource_routes(
            resource_url=resource_url,
            authorization_servers=[issuer_url],
            scopes_supported=["frontend:read", "frontend:write"],
        )
    )
    return app
