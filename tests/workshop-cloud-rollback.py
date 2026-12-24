"""Staging-only rollback rehearsal. The ingress guard outlives the app versions."""
import ast
import asyncio
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Dict

import httpx
import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
A, B, OUTSIDER = 990000100003, 990000100004, 994800106013
CANDIDATE = "d5db6d916383d3a6c5f71267c0f819296bbc09a9"
OLD_API = "1d90b854a0cfd9d1360c9e55564dd5cd1df3abe9"
OLD_WORKER = "00a77be5b52740d0754e1afc3d504feea653a602"
OLD_SITE = "0ce545ea67e074b1bb5e11c47844b43584312459"
DIGEST = "8f372189743b37ade9748ef402ebc5ca370db3baa01cfb552b695f1f86efce17"
STAGE = "https://hdvxbqublximmgbmmybl.supabase.co"
A_RESULT = "ac9402ec-1c66-4ea7-961d-aea6303600bf"
B_RESULT = "43ac8bf2-6805-4d82-95d2-e8891719cd72"
PATHS = {
    "trend-beta-results/qa-v4/29f7985d-326f-4b17-8360-2d25eab81af3/staging-beta-studio-light.mp4",
    "trend-beta-results/qa-v4/0eb6e0ed-dfe0-4a50-a934-b80ef51ab862/staging-beta-vertical-motion.mp4",
}
os.environ["WORKSPACE_AUTH_SECRET"] = secrets.token_urlsafe(48)
os.environ["CREATOR_PAYOUTS_ENABLED"] = "0"
os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"] = f"{A},{B}"


def query(sql, params=()):
    with psycopg.connect(
        host="aws-1-eu-west-3.pooler.supabase.com", port=5432, dbname="postgres",
        user="workshop_rollback_once.hdvxbqublximmgbmmybl",
        password=os.environ["WORKSHOP_ROLLBACK_DB_PASSWORD"], sslmode="verify-full",
        sslrootcert=str(Path(__file__).with_name("workshop-supabase-ca.crt")),
        connect_timeout=8, row_factory=dict_row, prepare_threshold=None,
    ) as db:
        cursor = db.execute(sql, params or None)
        return cursor.fetchall() if cursor.description else []


def storage_client():
    client = httpx.Client(base_url=STAGE, timeout=20, headers={"apikey": os.environ["WORKSHOP_ROLLBACK_STORAGE_PUBLIC_KEY"]})
    auth = client.post("/auth/v1/token?grant_type=password", json={
        "email":"workshop-rollback-once@example.invalid",
        "password":os.environ["WORKSHOP_ROLLBACK_STORAGE_PASSWORD"],
    })
    if auth.status_code != 200:
        client.close()
        raise RuntimeError(f"Staging Auth HTTP {auth.status_code}")
    client.headers["Authorization"] = "Bearer " + auth.json()["access_token"]
    return client


class HistoryQuery:
    def __init__(self, table):
        assert table == "workspace_video_generations"
        self.filters = []

    def select(self, columns):
        assert "storage_path" in columns
        return self

    def eq(self, column, value):
        assert column in ("id", "user_id")
        self.filters.append((column, value))
        return self

    def is_(self, column, value):
        assert (column, value) == ("deleted_at", "null")
        return self

    def limit(self, size):
        assert size == 1
        return self

    def execute(self):
        assert {column for column, _ in self.filters} == {"id", "user_id"}
        where = " and ".join(column + "=%s" for column, _ in self.filters)
        rows = query(f"select * from public.workspace_video_generations where deleted_at is null and {where}",
                     [value for _, value in self.filters])
        return SimpleNamespace(data=rows)


archive_calls = []


def rpc(name, params):
    def execute():
        assert name in ("nabex_video_archive_backfill", "nabex_video_archive_claim"), name
        assert not query("select id from workshop_cloud_rb_516693.archive_queue where status='pending'")
        archive_calls.append(name)
        return SimpleNamespace(data={})
    return SimpleNamespace(execute=execute)


database = SimpleNamespace(table=HistoryQuery, rpc=rpc)
db_supabase = ModuleType("db_supabase")
db_supabase.supabase = database
billing = ModuleType("billing_db")
billing.supabase = database
billing.resolve_billing_user_id = int
sys.modules["db_supabase"] = db_supabase
sys.modules["billing_db"] = billing

from app.services import workspace_auth
from app.services import trend_service
from unittest.mock import patch

kling4 = ModuleType("app.services.kling4_service")
kling4.workspace_job = lambda *_: None
sys.modules[kling4.__name__] = kling4


def source(revision, name, checkout=ROOT):
    return subprocess.check_output(["git", "-C", str(checkout), "show", f"{revision}:{name}"])


def module(revision, path, name):
    mod = ModuleType(name)
    mod.__file__ = str(ROOT / path)
    exec(compile(source(revision, path), mod.__file__, "exec"), mod.__dict__)
    return mod


def account(request):
    return workspace_auth.workspace_user_from_request(request)


def independent_gate(app):
    @app.middleware("http")
    async def require_member(request: Request, call_next):
        path = request.url.path
        protected = (path in {"/trends", "/trends.html", "/api/trends"} or
                     path.startswith(("/trend/", "/api/trends/", "/api/workspace/history")))
        if protected:
            user = account(request)
            identity = (user or {}).get("workspace_user_id")
            if identity not in (A, B):
                return JSONResponse({"detail": "Доступ только закрытой бете"}, status_code=403)
        # The rehearsal never starts or mutates a generation.
        if request.method not in ("GET", "HEAD"):
            return JSONResponse({"detail": "Новые задачи приостановлены"}, status_code=503)
        response = await call_next(request)
        if protected:
            response.headers["Cache-Control"] = "private, no-store"
        return response


def session(client, identity):
    client.cookies.clear()
    if identity:
        token = workspace_auth.create_access_token(user={"workspace_user_id":identity,"telegram_user_id":identity})
        client.cookies.set(workspace_auth.WORKSPACE_SESSION_COOKIE_NAME, token)


def download_route(storage, revision):
    def archive_access(*, storage_path, fallback_url, expires_in):
        assert storage_path in PATHS
        response = storage.post("/storage/v1/object/sign/" + storage_path, json={"expiresIn": 120})
        if response.status_code != 200:
            raise RuntimeError(f"Storage sign HTTP {response.status_code}")
        target = response.json().get("signedURL") or response.json().get("signedUrl")
        if target and target.startswith("/object/"):
            target = STAGE + "/storage/v1" + target
        assert target and target.startswith(STAGE + "/storage/v1/object/sign/")
        return {"download_url": target}

    env = dict(Any=Any, Dict=Dict, Depends=Depends, HTTPException=HTTPException, StreamingResponse=StreamingResponse,
        get_current_workspace_user=workspace_auth.get_current_workspace_user, httpx=httpx, asyncio=asyncio,
        re=re, supabase=database, _WORKSPACE_VIDEO_GENERATIONS_TABLE="workspace_video_generations",
        _build_workspace_video_access_urls=archive_access, _storage_content_type_to_ext=lambda *_:"mp4")
    path = "app/routers/web_workspace_api.py"
    wanted = {"workspace_history_download_item", "_proxy_workspace_video_download", "_workspace_video_download_filename"}
    for node in ast.parse(source(revision, path)).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted:
            node.decorator_list = []
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), env)
    return env["workspace_history_download_item"]


def snapshot():
    return (
        query("select * from workshop_cloud_rb_516693.trend_queue order by id"),
        query("select id,user_id,status,storage_path,mime_type,deleted_at from public.workspace_video_generations order by id"),
        query("select * from workshop_cloud_rb_516693.archive_queue order by id"),
    )


def serve_phase(label, site, api, worker, storage):
    app = FastAPI()
    independent_gate(app)
    app.include_router(api.router)

    @app.get("/trends")
    def site_page():
        return HTMLResponse(site)

    app.add_api_route("/api/workspace/history/{generation_id}/download", download_route(storage, CANDIDATE), methods=["GET"])
    before = len(archive_calls)
    asyncio.run(worker.main(once=True, archive_only=True))
    assert archive_calls[before:] == ["nabex_video_archive_backfill", "nabex_video_archive_claim"]

    settings = {"marketplace_enabled": True, "creation_enabled": False, "rewards_enabled": False, "payouts_enabled": False}
    with patch.object(trend_service, "one", return_value={"config":settings}), \
         patch.object(trend_service, "list_public", return_value={"items":[]}), \
         patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete":True}):
        with TestClient(app) as client:
            for identity, own, other in ((A, A_RESULT, B_RESULT), (B, B_RESULT, A_RESULT)):
                session(client, identity)
                assert client.get("/trends").content == site
                assert client.get("/api/trends").status_code == 200
                assert client.post("/api/trends/00000000-0000-0000-0000-000000000000/run",json={}).status_code == 503
                download = client.get(f"/api/workspace/history/{own}/download")
                assert download.status_code == 200 and hashlib.sha256(download.content).hexdigest() == DIGEST
                assert client.get(f"/api/workspace/history/{other}/download").status_code == 404
            for identity in (None, OUTSIDER):
                session(client, identity)
                assert client.get("/trends").status_code == 403
                assert client.get("/api/trends").status_code == 403
                assert client.post("/api/trends/00000000-0000-0000-0000-000000000000/run",json={}).status_code == 403
                assert client.get(f"/api/workspace/history/{A_RESULT}/download").status_code == 403
    print(f"{label}: A/B 200, outsider 403, foreign file 404, new start 503, two MP4 checksums matched", flush=True)


def main():
    old_checkout = Path(os.environ["WORKSHOP_OLD_SITE_TREE"])
    new_site = source(CANDIDATE, "production/timeweb/site/trends.html")
    old_site = source(OLD_SITE, "index.html", old_checkout)
    assert new_site != old_site
    api_new = module(CANDIDATE, "app/routers/trend_marketplace_api.py", "qa_api_new")
    api_old = module(OLD_API, "app/routers/trend_marketplace_api.py", "qa_api_old")
    worker_new = module(CANDIDATE, "worker_trends.py", "qa_worker_new")
    worker_old = module(OLD_WORKER, "worker_trends.py", "qa_worker_old")
    baseline = snapshot()
    assert baseline[0] == [{"id":"retained-queue", "buyer":A, "status":"queued"}]
    assert len(baseline[1]) == 2 and {row["storage_path"] for row in baseline[1]} == PATHS
    assert not baseline[2]
    with closing(storage_client()) as storage:
        try:
            for label, site, api, worker in (("Candidate", new_site, api_new, worker_new),
                                            ("Rollback", old_site, api_old, worker_old),
                                            ("Restored", new_site, api_new, worker_new)):
                serve_phase(label, site, api, worker, storage)
                assert snapshot() == baseline
        finally:
            storage.post("/auth/v1/logout")
    print(f"Queue and history preserved across all phases; two MP4s SHA-256 {DIGEST}", flush=True)


if __name__ == "__main__":
    main()



