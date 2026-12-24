"""Validate the exact draft main candidate against two read-only cloud staging results."""
import ast
import asyncio
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, Optional
from unittest.mock import patch

import httpx
import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

CANDIDATE = Path("candidate-release").resolve()
sys.path.insert(0, str(CANDIDATE))
STAGE = "https://hdvxbqublximmgbmmybl.supabase.co"
BUCKET = "trend-beta-results"
A, B, OUTSIDER = 990000100003, 990000100004, 994800106013
RESULTS = {A:"ac9402ec-1c66-4ea7-961d-aea6303600bf", B:"43ac8bf2-6805-4d82-95d2-e8891719cd72"}
ALLOWED_PATHS = {
    "qa-v4/29f7985d-326f-4b17-8360-2d25eab81af3/staging-beta-studio-light.mp4",
    "qa-v4/0eb6e0ed-dfe0-4a50-a934-b80ef51ab862/staging-beta-vertical-motion.mp4",
}
DIGEST = "8f372189743b37ade9748ef402ebc5ca370db3baa01cfb552b695f1f86efce17"
os.environ.update(SUPABASE_URL=STAGE, WORKSPACE_AUTH_SECRET=secrets.token_urlsafe(48),
                  TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS=f"{A},{B}",
                  TREND_GENERATION_ENABLED="0", CREATOR_PAYOUTS_ENABLED="0")


def sql(query, params=()):
    with psycopg.connect(host="aws-1-eu-west-3.pooler.supabase.com", port=5432, dbname="postgres",
                          user="workshop_publish_probe.hdvxbqublximmgbmmybl",
                          password=os.environ["WORKSHOP_PUBLISH_DB_PASSWORD"],
                          sslmode="verify-full", sslrootcert=str(Path(__file__).with_name("workshop-supabase-ca.crt")),
                          connect_timeout=8, row_factory=dict_row) as conn:
        return conn.execute(query, params or None).fetchall()


class History:
    def __init__(self, table):
        assert table == "workspace_video_generations"
        self.values = {}

    def select(self, columns):
        assert "storage_path" in columns
        return self

    def eq(self, column, value):
        assert column in {"id", "user_id"}
        self.values[column] = value
        return self

    def is_(self, column, value):
        assert (column, value) == ("deleted_at", "null")
        return self

    def limit(self, size):
        assert size == 1
        return self

    def execute(self):
        rows = sql("""select id,user_id,provider_video_url,
                         regexp_replace(storage_path,'^trend-beta-results/','') as storage_path,
                         mime_type,status,deleted_at
                      from public.workspace_video_generations
                      where id=%s and user_id=%s and deleted_at is null""",
                   (self.values["id"], int(self.values["user_id"])))
        return SimpleNamespace(data=rows)


class StorageBucket:
    def __init__(self, storage, bucket):
        assert bucket == BUCKET
        self.storage = storage

    def create_signed_url(self, key, expires):
        assert key in ALLOWED_PATHS
        response = self.storage.post(f"/storage/v1/object/sign/{BUCKET}/{key}", json={"expiresIn": expires})
        assert response.status_code == 200
        result = response.json()
        path = result.get("signedURL") or result.get("signedUrl")
        assert path and path.startswith("/object/sign/")
        return {"signedURL": "/storage/v1" + path}

    def get_public_url(self, _):
        raise RuntimeError("Public file fallback is disabled during this probe")


def attach_download(app, database, auth):
    source = CANDIDATE / "app/routers/web_workspace_api.py"
    from app.services.workspace_storage_urls import workspace_storage_public_url

    env = dict(Any=Any, Dict=Dict, Optional=Optional, Depends=Depends, HTTPException=HTTPException,
               StreamingResponse=StreamingResponse, get_current_workspace_user=auth.get_current_workspace_user,
               httpx=httpx, asyncio=asyncio, re=re, os=os, supabase=database, workspace_storage_public_url=workspace_storage_public_url,
               _WORKSPACE_VIDEO_GENERATIONS_TABLE="workspace_video_generations", _WORKSPACE_VIDEOS_BUCKET=BUCKET,
               _storage_content_type_to_ext=lambda *_: "mp4")
    needed = {"workspace_history_download_item", "_proxy_workspace_video_download", "_workspace_video_download_filename",
              "_build_workspace_video_access_urls", "_absolutize_supabase_url", "_extract_storage_signed_url",
              "_extract_storage_public_url"}
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in needed:
            node.decorator_list = []
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), env)
    assert needed <= env.keys()
    app.add_api_route("/api/workspace/history/{generation_id}/download", env["workspace_history_download_item"], methods=["GET"])


def main(storage):
    auth_response = storage.post("/auth/v1/token?grant_type=password", json={
        "email": "workshop-publish-probe@example.invalid",
        "password": os.environ["WORKSHOP_PUBLISH_STORAGE_PASSWORD"],
    })
    assert auth_response.status_code == 200, f"Staging auth HTTP {auth_response.status_code}"
    storage.headers["Authorization"] = "Bearer " + auth_response.json()["access_token"]

    database = SimpleNamespace(table=History, storage=SimpleNamespace(from_=lambda bucket: StorageBucket(storage, bucket)))
    db_module = ModuleType("db_supabase")
    db_module.supabase = database
    billing = ModuleType("billing_db")
    billing.resolve_billing_user_id = int
    billing.supabase = database
    sys.modules["db_supabase"] = db_module
    sys.modules["billing_db"] = billing
    kling4 = ModuleType("app.services.kling4_service")
    kling4.workspace_job = lambda *_: None
    sys.modules[kling4.__name__] = kling4

    from app.routers import trend_marketplace_api as api
    from app.services import workspace_auth

    api.ROOT = CANDIDATE / "production/timeweb/site"
    app = FastAPI()
    app.include_router(api.page_router)
    app.include_router(api.router)
    attach_download(app, database, workspace_auth)

    settings = sql("select config from trend_settings where singleton")[0]
    assert settings["config"]["marketplace_enabled"] is True
    assert settings["config"]["rewards_enabled"] is False and settings["config"]["payouts_enabled"] is False
    trend = "a0517e62-5850-4b0d-aade-163ae790fe01"
    routes = (f"/api/trends/{trend}/run", f"/api/creator/trends/{trend}/test-generate")
    cookie = workspace_auth.WORKSPACE_SESSION_COOKIE_NAME
    origin = {"Origin":"http://testserver"}
    with patch.object(api.svc, "one", return_value=settings), \
         patch.object(api.svc, "list_public", return_value={"items": []}), \
         patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete":True}), \
         patch.object(api.svc, "start_generation", side_effect=AssertionError("No dispatch in ready-file mode")) as start:
        with TestClient(app) as client:
            for label, identity, other in (("A", A, B), ("B", B, A)):
                client.cookies.set(cookie, workspace_auth.create_access_token(user={"workspace_user_id":identity,"telegram_user_id":identity}))
                assert client.get("/trends").status_code == 200
                assert client.get("/api/trends").status_code == 200
                for path in routes:
                    assert client.post(path, json={}, headers=origin).status_code == 503
                prefix = "/api/workspace/history/"
                own = client.get(prefix+RESULTS[identity]+"/download")
                assert own.status_code == 200 and hashlib.sha256(own.content).hexdigest() == DIGEST
                assert own.headers["content-disposition"].startswith("attachment;")
                assert client.get(prefix+RESULTS[other]+"/download").status_code == 404
                print(f"{label}: stock page and catalogue 200, both starts 503, own MP4 SHA-256 {DIGEST}, foreign 404")
            client.cookies.set(cookie, workspace_auth.create_access_token(user={"workspace_user_id":OUTSIDER}))
            assert client.get("/trends").status_code == 403 and client.get("/api/trends").status_code == 403
            assert not start.called
            print("Unlisted account 403; stock signing, Workspace downloads and ready-file guard verified")


if __name__ == "__main__":
    with closing(httpx.Client(base_url=STAGE, timeout=20, headers={"apikey":os.environ["WORKSHOP_PUBLISH_PUBLIC_KEY"]})) as storage:
        try:
            main(storage)
        finally:
            if "Authorization" in storage.headers:
                storage.post("/auth/v1/logout")

