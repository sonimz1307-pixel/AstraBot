"""Mount the release application for a read-only staging rehearsal."""
import base64
import json
import os
import re

from fastapi.responses import JSONResponse

PROJECT_REF = "hdvxbqublximmgbmmybl"
STAGING_ORIGIN = "https://" + PROJECT_REF + ".supabase.co"
API_HOST = "nabex-gpt-image26-backend-staging-fqw8.onrender.com"
SITE_ORIGIN = "https://nabex-gpt-image26-staging-fqw8.onrender.com"

key = os.environ.get("NABEX_WORKSPACE_QA_SUPABASE_SERVICE_KEY", "")
try:
    segment = key.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
except (IndexError, ValueError) as exc:
    raise RuntimeError("Missing dedicated staging credential") from exc
if claims.get("ref") != PROJECT_REF or claims.get("role") != "service_role":
    raise RuntimeError("Refusing a credential outside the rehearsal project")

os.environ.update(
    SUPABASE_URL=STAGING_ORIGIN,
    SUPABASE_SERVICE_KEY=key,
    WORKSPACE_VIDEOS_BUCKET="trend-beta-results",
    WORKSPACE_ALLOWED_ORIGINS=SITE_ORIGIN,
    TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS="990000100003,990000100004",
    CREATOR_PAYOUTS_ENABLED="0",
    TREND_CREATION_ENABLED="0",
    NABEX_STAGING_GENERATION_DISABLED="1",
)
if len(os.environ.get("WORKSPACE_AUTH_SECRET", "")) < 32:
    raise RuntimeError("Missing isolated Workspace session secret")

from main import app as release_app

READ = re.compile(r"/api/workspace/(?:health|me|legal/status|history(?:/[^/]+(?:/download)?)?)|/api/trends(?:/config|/[^/]+|/media/[^/]+)?")


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        # Do not start payment recovery, bot polling, or task consumers.
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return
    path, method = scope.get("path", ""), scope.get("method", "")
    if (method == "POST" and path == "/api/workspace/auth/email-login") or (
        method in {"GET", "OPTIONS"} and READ.fullmatch(path)
    ) or (method == "OPTIONS" and path == "/api/workspace/auth/email-login"):
        return await release_app(scope, receive, send)
    if path == "/qa-health" and method == "GET":
        return await JSONResponse({"fixture": "full-workspace-staging", "writes": "login-only"})(scope, receive, send)
    return await JSONResponse({"detail": "Operation disabled on staging"}, status_code=403)(scope, receive, send)
