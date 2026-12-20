"""Local stdio MCP prototype. Do not expose publicly without OAuth."""
from mcp.server.fastmcp import FastMCP
from .timeweb_client import TimewebClient

mcp = FastMCP("NABEX Infrastructure")

@mcp.tool()
def list_servers() -> list[dict]:
    """Read status of approved NABEX servers."""
    return TimewebClient().servers()

@mcp.tool()
def server_statistics(server_id: int) -> dict:
    """Read last hour of CPU, RAM, disk and network statistics."""
    return TimewebClient().statistics(server_id)

if __name__ == "__main__":
    mcp.run(transport="stdio")
