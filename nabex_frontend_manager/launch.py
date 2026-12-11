"""Local-only launch entrypoint. Deployment behind HTTPS is a separate step."""
import logging
import os
from pathlib import Path

from .stage import Stage
from .tool_boundary import FrontendTools
from .workos_verifier import WorkOSVerifier
from .mcp_adapter import build_server, build_streamable_http_app

STAGING_ROOT = Path("/srv/nabex-frontend-manager/staging")


def build_app():
    if os.geteuid() == 0:
        raise RuntimeError("Frontend Manager must not run as root")
    issuer = os.environ["NABEX_FRONTEND_ISSUER"]
    resource = os.environ["NABEX_FRONTEND_RESOURCE"]
    organization = os.environ["NABEX_FRONTEND_ORGANIZATION"]
    client_id = os.environ["NABEX_FRONTEND_CLIENT_ID"]
    subjects = {s.strip() for s in os.environ["NABEX_FRONTEND_SUBJECTS"].split(",") if s.strip()}
    verifier = WorkOSVerifier(issuer, resource, organization, client_id, subjects)
    stage = Stage(STAGING_ROOT)
    # Verify directory ownership, permissions and readability at startup.
    with stage._directory():
        pass
    server = build_server(FrontendTools(stage), verifier, issuer, resource)
    return build_streamable_http_app(server, issuer, resource)


def log_missing_bearer(app):
    logger = logging.getLogger("uvicorn.error")

    async def wrapped(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp" and scope["method"] == "POST":
            if not any(
                name == b"authorization" and value.lower().startswith(b"bearer ")
                for name, value in scope["headers"]
            ):
                logger.info("NABEX frontend OAuth rejected: bearer-missing")
        await app(scope, receive, send)

    return wrapped


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(log_missing_bearer(build_app()), host="127.0.0.1", port=8876,
                proxy_headers=False, access_log=False)
