"""Temporary staging bootstrap: health only, no MCP or upstream access."""
import os
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
import uvicorn

async def health(request):
    return JSONResponse({"status": "bootstrap", "mcp_enabled": False},
                        headers={"Cache-Control": "no-store"})

app = Starlette(routes=[Route("/healthz", health, methods=["GET"])])

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8877")))
