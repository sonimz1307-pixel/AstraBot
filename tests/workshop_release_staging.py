"""Mount the release application for a read-only staging rehearsal."""
import base64
import json
import os
import re
import asyncio
import hashlib
from uuid import UUID

import httpx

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
    TREND_PUBLIC_ORIGIN="https://" + API_HOST,
)
if len(os.environ.get("WORKSPACE_AUTH_SECRET", "")) < 32:
    raise RuntimeError("Missing isolated Workspace session secret")

from main import app as release_app

READ = re.compile(r"/api/workspace/(?:health|me|legal/status|history(?:/[^/]+(?:/download)?)?)|/api/trends(?:/config|/[^/]+|/media/[^/]+)?")
FIXTURE_RUN = None
if os.environ.get("NABEX_QA_QUEUE_PASSWORD"):
    from fastapi import HTTPException
    from app.services import trend_service
    from workshop_cloud_queue import TEST_CARD, enqueue

    FIXTURE_RUN = f"/api/trends/{TEST_CARD}/run"

    def start_fixture(card, buyer, payload):
        if payload.get("synthetic") is not True or set(payload) != {"synthetic", "idempotency_key"}:
            raise HTTPException(400, "Only a synthetic request is accepted")
        try:
            return enqueue(card, buyer, payload["idempotency_key"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, "Fixture rejected") from exc

    # Normal route, session, and admission checks, with no balance or provider writes.
    trend_service.start_generation = start_fixture


def restore_fixture_previews():
    """Copy the approved staging objects using Storage API, never SQL metadata."""
    manifest = json.loads(os.environ["NABEX_WORKSHOP_PREVIEW_REPAIR"])
    if len(manifest) != 9 or sum(row["kind"] == "preview" for row in manifest) != 6:
        raise RuntimeError("Unexpected preview repair scope")
    headers = {"apikey": key, "Authorization": "Bearer " + key}
    with httpx.Client(base_url=STAGING_ORIGIN, headers=headers, timeout=18, follow_redirects=False) as client:
        buckets = client.get("/storage/v1/bucket")
        buckets.raise_for_status()
        bucket = next((entry for entry in buckets.json() if entry.get("id") == "trend-public"), None)
        if bucket is None:
            created = client.post("/storage/v1/bucket", json={"id": "trend-public", "name": "trend-public", "public": False})
            created.raise_for_status()
            info = client.get("/storage/v1/bucket/trend-public")
            info.raise_for_status()
            bucket = info.json()
        if bucket.get("public") is not False:
            raise RuntimeError("Preview bucket must be private")
        for row in manifest:
            source = row["source"]
            if not re.fullmatch(r"qa-v4/[a-f0-9-]{36}/staging-beta-[a-z-]+\.(png|mp4)", source):
                raise RuntimeError("Unexpected staging fixture path")
            suffix = source.rsplit(".", 1)[1]
            destination = "/".join(("trends", str(UUID(row["trend"])), "versions", str(UUID(row["version"])), str(UUID(row["id"])) + "." + suffix))
            existing = client.get("/storage/v1/object/authenticated/trend-beta-results/" + source)
            existing.raise_for_status()
            if hashlib.sha256(existing.content).hexdigest() != row["sha256"]:
                raise RuntimeError("Staging fixture checksum mismatch")
            result = client.get("/storage/v1/object/authenticated/trend-public/" + destination)
            if result.status_code in {400, 404}:
                mime = "image/png" if suffix == "png" else "video/mp4"
                uploaded = client.post("/storage/v1/object/trend-public/" + destination,
                                       content=existing.content, headers={"Content-Type": mime, "x-upsert": "false"})
                uploaded.raise_for_status()
                result = client.get("/storage/v1/object/authenticated/trend-public/" + destination)
            result.raise_for_status()
            if hashlib.sha256(result.content).hexdigest() != row["sha256"]:
                raise RuntimeError("Repaired object checksum mismatch")
    print("Nine staging media objects verified", flush=True)


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        # Do not start payment recovery, bot polling, or task consumers.
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                if os.environ.get("NABEX_WORKSHOP_PREVIEW_REPAIR"):
                    try:
                        await asyncio.to_thread(restore_fixture_previews)
                    except Exception as exc:
                        await send({"type": "lifespan.startup.failed", "message": "Staging preview repair failed: " + type(exc).__name__})
                        return
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return
    path, method = scope.get("path", ""), scope.get("method", "")
    if (method in {"POST", "OPTIONS"} and path in {"/api/workspace/auth/email-login", FIXTURE_RUN}) or (
        method in {"GET", "OPTIONS"} and READ.fullmatch(path)
    ):
        return await release_app(scope, receive, send)
    if path == "/qa-health" and method == "GET":
        return await JSONResponse({"fixture": "full-workspace-staging", "writes": "synthetic-only" if FIXTURE_RUN else "login-only"})(scope, receive, send)
    return await JSONResponse({"detail": "Operation disabled on staging"}, status_code=403)(scope, receive, send)
