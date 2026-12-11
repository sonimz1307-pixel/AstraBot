"""MCP adapter; an OAuth verifier must be provided by the deployment integration."""
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl
from starlette.responses import JSONResponse
from starlette.routing import Route

from .tool_boundary import FrontendTools, Principal


def build_server(tools: FrontendTools, verifier, issuer: str, resource: str):
    if verifier is None or not issuer.startswith("https://") or not resource.startswith("https://"):
        raise ValueError("verified HTTPS OAuth configuration required")
    server = FastMCP(
        "NABEX Frontend Manager",
        token_verifier=verifier,
        auth=AuthSettings(
            # Pydantic URL objects normalize origin URLs with a trailing slash.
            # The public resource metadata route below preserves WorkOS's exact issuer.
            issuer_url=AnyHttpUrl(issuer),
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
    """Build the HTTP app and preserve the authorization server's exact issuer URI."""
    app = server.streamable_http_app()
    resource_url = AnyHttpUrl(resource)
    metadata_path = urlsplit(str(build_resource_metadata_url(resource_url))).path

    # FastMCP/Pydantic serializes origin-only AnyHttpUrl values with a trailing slash.
    # WorkOS issuer identifiers must be compared exactly, so replace only this public
    # metadata route with JSON built from the original issuer string.
    async def protected_resource_metadata(_request):
        return JSONResponse(
            {
                "resource": resource,
                "authorization_servers": [issuer],
                "scopes_supported": ["frontend:read", "frontend:write"],
                "bearer_methods_supported": ["header"],
            }
        )

    app.router.routes = [
        route for route in app.router.routes
        if getattr(route, "path", None) != metadata_path
    ]
    app.router.routes.append(
        Route(metadata_path, endpoint=protected_resource_metadata, methods=["GET"])
    )
    return app
