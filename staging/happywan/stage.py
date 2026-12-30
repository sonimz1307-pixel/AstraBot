"""Offline HappyWan acceptance service for an isolated staging deployment."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from urllib.request import Request as HTTPRequest, urlopen

import httpx
import redis
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from unittest.mock import patch

ROOT = Path.cwd()
SITES = {"timeweb": ROOT / "production/timeweb/site", "workspace": ROOT / "web_workspace_frontend"}
MOCK_ORIGIN = "https://nabex-gpt-image26-backend-staging-fqw8.onrender.com"
FIXTURE = ROOT / "tests/fixtures/happywan-confirmation.mp4"
USER = 4242
SOURCE_COMMIT = "9a5b5be97120808c55ae2b5a4e23751f0d59b85d"
SESSION_TOKEN = ContextVar("staging_session_token", default="")
GEN = {}
COUNTS = {"create": 0, "poll": 0, "archive": 0}

def local_address():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def sql_call(op, **args):
    req = HTTPRequest(os.environ["HW_LEDGER"] + "/" + op,
                      data=json.dumps(args).encode(), headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=12) as response:
        return json.load(response)


class Table:
    def __init__(self, name):
        self.name = name
        self.filters = {}
        self.maximum = 100
        self.change = None
        self.inserted = None

    def select(self, *_args, **_kwargs): return self
    def order(self, *_args, **_kwargs): return self
    def range(self, *_args): return self

    def eq(self, name, value):
        self.filters[name] = value
        return self

    def is_(self, name, _value): return self.eq(name, None)

    def limit(self, limit):
        self.maximum = limit
        return self

    def update(self, change):
        self.change = change
        return self

    def insert(self, data):
        self.inserted = data
        return self

    def execute(self):
        if self.name == "bot_balance_ledger":
            op = "update-meta" if self.change is not None else "ledger"
            return SimpleNamespace(data=sql_call(op, filters=self.filters, change=self.change, limit=self.maximum))
        assert self.name == "workspace_video_generations", self.name
        if self.inserted is not None:
            info = dict(self.inserted)
            if info["id"] in GEN:
                raise ValueError("duplicate workspace generation ID")
            GEN[info["id"]] = info
            return SimpleNamespace(data=[info])
        rows = [item for item in GEN.values() if all(str(item.get(k)) == str(v) for k, v in self.filters.items())]
        if self.change is not None:
            for row in rows:
                row.update(self.change)
        return SimpleNamespace(data=rows[:self.maximum], count=len(rows))


def frontend(variant):
    source = (SITES[variant] / "app.js").read_text(encoding="utf-8")
    source, count = re.subn(r"const FIXED_API_BASE = .*?;\n(?=const DEFAULT_API_BASE)",
                            "const FIXED_API_BASE = window.location.origin;\n", source, count=1, flags=re.S)
    assert count == 1
    return Response(source, media_type="text/javascript")


def serve(redis_url, http_port, data_folder):
    os.environ.update(
        REDIS_URL=redis_url,
        HAPPYWAN_STAGING_MODE="true",
        HAPPYWAN_WORKER_ENABLED="true",
        HAPPYWAN_STAGING_CONFIRMATION="I_CONFIRM_HAPPYWAN_STAGING_ONLY",
        HAPPYWAN_GENERATION_ENABLED="true",
        HAPPYWAN_QUEUE_NAME="happywan-workspace-mock-staging",
        HAPPYWAN_STAGING_API_ORIGIN=MOCK_ORIGIN,
        SUPABASE_URL="https://happywan-stage-fixture.invalid",
        HAPPYWAN_STAGING_SUPABASE_HOST="happywan-stage-fixture.invalid",
    )
    token_digest = os.environ["HW_STAGING_TOKEN_SHA256"]
    if not re.fullmatch(r"[0-9a-f]{64}", token_digest):
        raise RuntimeError("A staging token digest is required")
    internal_origin = f"http://127.0.0.1:{http_port}"
    public_origin = os.environ.get("HW_PUBLIC_ORIGIN", internal_origin).rstrip("/")
    host = urlsplit(public_origin)
    if public_origin != internal_origin and (
        host.scheme != "https" or not host.hostname or not host.hostname.endswith(".onrender.com")
        or host.netloc != host.hostname or host.path or host.query or host.fragment
    ):
        raise RuntimeError("Expected the isolated Render service origin")
    resolve = socket.getaddrinfo
    def loopback_only(host, *args, **kwargs):
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            raise RuntimeError("Non-local network disabled for the rehearsal")
        return resolve(host, *args, **kwargs)
    socket.getaddrinfo = loopback_only

    import billing_db
    import happywan_billing as billing
    import happywan_config as config
    import happywan_staging_kie as native_mock
    import happywan_worker as worker
    import queue_redis as queue
    from app.routers import web_workspace_api as api
    from app.services import kling4_service

    # The staging guard only checks presence. No Supabase client is constructed.
    os.environ["SUPABASE_SERVICE_KEY"] = "local-fixture"

    provider_fixture_path = "/api/workspace" + native_mock.FIXTURE_ROUTE
    provider_result = MOCK_ORIGIN + provider_fixture_path
    archive = data_folder / "archive"
    archive.mkdir()
    real_transport = native_mock.staging_kie_transport

    def counted_transport(job_id):
        transport = real_transport(job_id)

        def count_and_respond(request):
            response = transport.handler(request)
            if request.method == "POST":
                COUNTS["create"] += 1
            elif request.method == "GET":
                COUNTS["poll"] += 1
            return response

        return httpx.MockTransport(count_and_respond)

    def local_media_url(url):
        if url == provider_result:
            return internal_origin + provider_fixture_path
        if url.startswith(public_origin + "/archive/"):
            return internal_origin + url.removeprefix(public_origin)
        return url

    class Storage:
        def from_(self, _bucket): return self
        def create_signed_url(self, path, _expires):
            assert (archive / path).is_file()
            return {"signedURL": public_origin + "/archive/" + path}

    def rpc(name, params):
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=sql_call("rpc", name=name, params=params)))

    supabase = SimpleNamespace(table=Table, rpc=rpc, storage=Storage())

    def archive_file(*, local_path, user_id, generation_id, content_type):
        assert user_id == USER and content_type.startswith("video/mp4")
        filename = generation_id + ".mp4"
        dest = archive / filename
        assert not dest.exists()
        shutil.copyfile(local_path, dest)
        assert dest.read_bytes() == FIXTURE.read_bytes()
        COUNTS["archive"] += 1
        return {"storage_path": filename, "mime_type": "video/mp4", "file_size_bytes": dest.stat().st_size}

    async def user_fixture(request: Request):
        if not SESSION_TOKEN.get():
            raise HTTPException(401, "Staging fixture session required")
        if request.url.path == "/api/workspace/video/run":
            form = await request.form()
            if form.get("provider") != "happywan":
                raise HTTPException(400, "Only the HappyWan fixture is available")
        return {"id": USER, "telegram_user_id": USER, "display_name": "HappyWan staging"}

    async def no_external_downloader(**_kwargs): return None

    def balance(_user_id=USER): return sql_call("balance")["balance"]

    @asynccontextmanager
    async def lifespan(_app):
        with ExitStack() as stack:
            for mod, field, value in (
                (api, "supabase", supabase), (billing, "supabase", supabase),
                (billing_db, "supabase", supabase),
                (billing_db, "resolve_billing_user_id", lambda uid: uid),
                (billing, "resolve_billing_user_id", lambda uid: uid),
                (api, "ensure_user_row", lambda *_a, **_k: None), (api, "get_balance", balance),
                (api, "ensure_workspace_account_from_claims", lambda user: user),
                (api, "current_legal_acceptance_status", lambda **_: {"complete": True}),
                (api, "account_to_workspace_user_payload", lambda account: account),
                (api, "create_access_token", lambda **_: SESSION_TOKEN.get()),
                (api, "_workspace_subscription_payload", lambda *_: None),
                (api, "get_workspace_generation_row", lambda uid, ident: GEN.get(str(ident)) if uid == USER else None),
                (kling4_service, "workspace_job", lambda *_a, **_k: None),
                (api, "_archive_workspace_video_via_downloader", no_external_downloader),
                (api, "_upload_workspace_video_file", archive_file),
                (api, "workspace_storage_download_url", local_media_url),
                (native_mock, "staging_kie_transport", counted_transport),
            ):
                stack.enter_context(patch.object(mod, field, value))
            assert config.happywan_worker_startup_allowed() and config.happywan_queue_redis_url_allowed()
            worker.assert_happywan_queue_isolated(config.HAPPYWAN_QUEUE_NAME)
            consumer = asyncio.create_task(worker._happywan_worker_slot(1))
            try:
                yield
            finally:
                consumer.cancel()
                await asyncio.gather(consumer, return_exceptions=True)
                await queue._reset_redis_client()

    app = FastAPI(lifespan=lifespan)
    app.dependency_overrides[api.get_current_workspace_user] = user_fixture
    app.dependency_overrides[api.get_authenticated_workspace_user] = user_fixture

    @app.middleware("http")
    async def protect_staging(request, call_next):
        path = request.url.path
        if path == "/healthz":
            return await call_next(request)
        internal_media = path == provider_fixture_path or re.fullmatch(r"/archive/[a-f\d-]{36}\.mp4", path)
        if (internal_media and request.client.host == "127.0.0.1"
                and request.headers.get("host") == f"127.0.0.1:{http_port}"):
            return await call_next(request)
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(hashlib.sha256(bearer.encode()).hexdigest(), token_digest):
            return JSONResponse({"detail": "Staging fixture session required"}, status_code=401)
        if path.startswith("/api/") and not (
            path in {
                "/api/workspace/me", "/api/workspace/balance", "/api/workspace/balance/history",
                "/api/workspace/video/run", "/api/workspace/history",
            }
            or re.fullmatch(r"/api/workspace/history/[a-f\d-]{36}(/download)?", path)
        ):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if request.method not in {"GET", "HEAD"} and not (
            request.method == "POST" and path == "/api/workspace/video/run"
        ):
            return JSONResponse({"detail": "Not found"}, status_code=404)

        session = SESSION_TOKEN.set(bearer)
        try:
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = "connect-src 'self'; form-action 'self'; frame-ancestors 'none'"
            return response
        finally:
            SESSION_TOKEN.reset(session)

    @app.get("/healthz")
    def health():
        return {"ok": True, "sourceCommit": SOURCE_COMMIT, "provider": "mock", "ledger": "disposable"}

    @app.get("/api/workspace/balance")
    def balance_route(_user=Depends(user_fixture)):
        return {"ok": True, "balance_tokens": balance()}

    @app.get("/archive/{name}")
    def archive_route(name: str):
        if not re.fullmatch(r"[a-f\d-]{36}\.mp4", name) or not (archive / name).is_file():
            raise HTTPException(404, "Not archived")
        return FileResponse(archive / name, media_type="video/mp4")

    @app.get("/fixture/status")
    async def fixture_status():
        client = await queue.get_redis(config.HAPPYWAN_QUEUE_NAME)
        return {**COUNTS, "generations": len(GEN), "balance": balance(),
                "job_status": [(item.get("status"), item.get("error_code"), item.get("error_message")) for item in GEN.values()],
                "queue": await client.xlen(queue._reliable_stream_key(config.HAPPYWAN_QUEUE_NAME)),
                "rows": sql_call("ledger", filters={}, limit=100)}

    @app.get("/{variant}/app.js")
    def app_script(variant: str):
        if variant not in SITES:
            raise HTTPException(404)
        return frontend(variant)

    app.include_router(api.router)
    for variant, site in SITES.items():
        app.mount("/" + variant, StaticFiles(directory=site, html=True), name=variant)
    app.mount("/", StaticFiles(directory=SITES["timeweb"], html=True), name="assets")
    server = uvicorn.Server(uvicorn.Config(
        app, host=os.environ.get("HW_BIND_HOST", "127.0.0.1"), port=http_port,
        proxy_headers=False, access_log=False, log_level="warning",
    ))
    server.run()


if __name__ == "__main__":
    for name in list(os.environ):
        if re.search(r"KIE|SUPABASE|TELEGRAM|BOT_TOKEN|REDIS_URL|HAPPYWAN_", name, re.I):
            del os.environ[name]
    exe = os.environ.get("HW_REDIS_EXE", "redis-server")
    port = local_address()
    with tempfile.TemporaryDirectory(prefix="happywan-workspace-preview-") as scratch:
        folder = Path(scratch)
        config = folder / "redis.conf"
        config.write_text(f'bind 127.0.0.1\nport {port}\nprotected-mode yes\nsave ""\nappendonly no\n', encoding="ascii")
        with (folder / "redis.log").open("w+b") as output:
            p = subprocess.Popen([str(exe), str(config)], cwd=folder, stdout=output, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            client = redis.Redis(host="127.0.0.1", port=port, db=15, socket_connect_timeout=1, socket_timeout=1)
            try:
                for _ in range(100):
                    try:
                        if client.ping(): break
                    except redis.RedisError:
                        if p.poll() is not None: raise
                        time.sleep(.1)
                assert client.ping() and client.dbsize() == 0
                print("Isolated Redis", client.info("server")["redis_version"], flush=True)
                serve(f"redis://127.0.0.1:{port}/15", int(sys.argv[1]), folder)
            finally:
                client.close()
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=10)
                print("Isolated Redis stopped", flush=True)
