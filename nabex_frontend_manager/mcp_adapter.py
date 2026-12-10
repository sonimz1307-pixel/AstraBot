"""MCP adapter; an OAuth verifier must be provided by the deployment integration."""
from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl
from .tool_boundary import FrontendTools, Principal

def build_server(tools: FrontendTools, verifier, issuer: str, resource: str):
    if verifier is None or not issuer.startswith("https://") or not resource.startswith("https://"):
        raise ValueError("verified HTTPS OAuth configuration required")
    server = FastMCP(
        "NABEX Frontend Manager",
        token_verifier=verifier,
        auth=AuthSettings(issuer_url=AnyHttpUrl(issuer),
                          resource_server_url=AnyHttpUrl(resource),
                          required_scopes=["frontend:read"]),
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
