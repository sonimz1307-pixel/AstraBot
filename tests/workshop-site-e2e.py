"""Run one synthetic Trend against the scoped cloud-staging database and Storage."""
import ast
import asyncio
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from typing import Any, Dict
import base64
import hashlib
import io
import os
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from uuid import UUID
from unittest.mock import patch

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from PIL import Image
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from playwright.sync_api import sync_playwright
from starlette.staticfiles import StaticFiles
import uvicorn

BASE = "https://hdvxbqublximmgbmmybl.supabase.co"
TREND = "a0517e62-5850-4b0d-aade-163ae790fe01"
VERSION = "a0517e62-5850-4b0d-aade-163ae790fe02"
ASSET = "a0517e62-5850-4b0d-aade-163ae790fe05"
SLOT = "a0517e62-5850-4b0d-aade-163ae790fe04"
BUYER = 994800107002
WORKER = "staging-beta-worker-once"
KEY = "cloud-trends-once-a0517e62"
ARCHIVE = f"{BUYER}/qa-once-a0517e62.mp4"
INPUT = f"trends/{TREND}/versions/{VERSION}/input/{ASSET}.png"
DIGEST = "8f372189743b37ade9748ef402ebc5ca370db3baa01cfb552b695f1f86efce17"
SOURCE_URL = "http://127.0.0.1/qa-fixture/a0517e62.mp4"
os.environ["SUPABASE_URL"] = BASE
os.environ["WORKSPACE_AUTH_SECRET"] = secrets.token_urlsafe(48)
os.environ["TREND_WORKSHOP_ALLOWED_ACCOUNT_IDS"] = f"{BUYER},{BUYER + 1}"
os.environ["CREATOR_PAYOUTS_ENABLED"] = "0"
ORIGIN = "http://127.0.0.1:18765"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def adapt(value):
    if isinstance(value, (dict, list)):
        return Jsonb(value)
    return value


def sql(statement, params=(), validate=None):
    with psycopg.connect(
        host="aws-1-eu-west-3.pooler.supabase.com", port=5432, dbname="postgres",
        user="workshop_trends_once.hdvxbqublximmgbmmybl",
        password=os.environ["WORKSHOP_ONCE_DB_PASSWORD"], sslmode="verify-full",
        sslrootcert=str(Path(__file__).with_name("workshop-supabase-ca.crt")),
        connect_timeout=8, row_factory=dict_row, prepare_threshold=None,
    ) as connection:
        cursor = connection.execute(statement, tuple(map(adapt, params)))
        rows = cursor.fetchall() if cursor.description else []
        if validate:
            validate(rows)
        return [{k: str(v) if isinstance(v, UUID) else v for k, v in row.items()} for row in rows]


class Query:
    def __init__(self, table):
        self.table = table
        self.columns = "*"
        self.filters = []
        self.ordering = []
        self.maximum = None

    def select(self, columns):
        self.columns = columns
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def order(self, column):
        self.ordering.append(column)
        return self

    def limit(self, maximum):
        self.maximum = int(maximum)
        return self

    def execute(self):
        query = f"select {self.columns} from public.{self.table}"
        if self.filters:
            query += " where " + " and ".join(column + " = %s" for column, _ in self.filters)
        if self.ordering:
            query += " order by " + ",".join(self.ordering)
        if self.maximum is not None:
            query += f" limit {self.maximum}"
        return SimpleNamespace(data=sql(query, [value for _, value in self.filters]))


def rpc(name, params):
    def execute():
        args = ", ".join(f"{key} => %s" for key in params)

        def check_archive_scope(rows):
            if name == "nabex_video_archive_claim":
                data = rows[0]["data"]
                if data and data["generation_id"] != generation:
                    raise RuntimeError("Archive claim outside this rehearsal")

        rows = sql(f"select public.{name}({args}) as data", params.values(), validate=check_archive_scope)
        return SimpleNamespace(data=rows[0]["data"] if rows else None)
    return SimpleNamespace(execute=execute)


client = httpx.Client(base_url=BASE, timeout=20, headers={"apikey": os.environ["WORKSHOP_ONCE_STORAGE_API_KEY"]})
auth = client.post("/auth/v1/token?grant_type=password", json={
    "email": "workshop-storage-once@example.invalid",
    "password": os.environ["WORKSHOP_ONCE_STORAGE_PASSWORD"],
})
if auth.status_code != 200:
    raise RuntimeError(f"Staging Auth HTTP {auth.status_code}")
client.headers["Authorization"] = "Bearer " + auth.json()["access_token"]


class Bucket:
    def __init__(self, name):
        self.name = name

    def upload(self, path, raw, options):
        reply = client.post(f"/storage/v1/object/{self.name}/{path}", content=raw,
                            headers={"content-type": options["content-type"]})
        if reply.status_code != 200:
            raise RuntimeError(f"Staging upload HTTP {reply.status_code}")

    def download(self, path):
        reply = client.get(f"/storage/v1/object/authenticated/{self.name}/{path}")
        if reply.status_code != 200:
            raise RuntimeError(f"Staging download HTTP {reply.status_code}")
        return reply.content

    def create_signed_url(self, path, ttl):
        reply = client.post(f"/storage/v1/object/sign/{self.name}/{path}", json={"expiresIn": ttl})
        if reply.status_code != 200:
            raise RuntimeError(f"Staging signing HTTP {reply.status_code}")
        return reply.json()


db = SimpleNamespace(table=Query, rpc=rpc, storage=SimpleNamespace(from_=Bucket, get_bucket=lambda _: {"public": False}))
billing = ModuleType("billing_db")
billing.supabase = db
billing.resolve_billing_user_id = int
sys.modules["billing_db"] = sys.modules["db_supabase"] = billing

import app.routers
ww = ModuleType("app.routers.web_workspace_api")
ww.supabase = db
sys.modules[ww.__name__] = ww
app.routers.web_workspace_api = ww
import worker_trends as worker

fixture = base64.b64decode(os.environ["WORKSHOP_ONCE_STORAGE_MP4_A"] + os.environ["WORKSHOP_ONCE_STORAGE_MP4_B"], validate=True)
assert hashlib.sha256(fixture).hexdigest() == DIGEST


def insert_history(row):
    columns = ",".join(row)
    values = ",".join("%s" for _ in row)
    sql(f"insert into workspace_video_generations ({columns}) values ({values})", row.values())


async def external_archive(**kwargs):
    return None


async def download_provider(source):
    if source != SOURCE_URL:
        raise RuntimeError("Unexpected provider URL")
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as stream:
        stream.write(fixture)
    return stream.name, len(fixture), "video/mp4"


def archive_file(*, local_path, user_id, generation_id, content_type):
    assert int(user_id) == BUYER and generation_id == generation
    data = Path(local_path).read_bytes()
    Bucket("trend-beta-results").upload(ARCHIVE, data, {"content-type": content_type})
    return dict(storage_path=ARCHIVE, file_size_bytes=len(data), mime_type=content_type)


ww._insert_workspace_generation = insert_history
ww._archive_workspace_video_via_downloader = external_archive
ww._download_video_to_tempfile = download_provider
ww._upload_workspace_video_file = archive_file
ww._WorkspaceStoragePayloadTooLargeError = type("StoragePayloadTooLarge", (RuntimeError,), {})


async def synthetic_provider(run, version, references, *, on_task_id):
    assert run["id"] == run_id and len(references) == 1 and references[0].startswith(BASE + "/")
    reply = client.get(references[0])
    assert reply.status_code == 200 and hashlib.sha256(reply.content).hexdigest() == sql("select sha256 from trend_assets where id=%s", (ASSET,))[0]["sha256"]
    await on_task_id("fixture-a0517e62")
    sql("update workspace_video_generations set provider_task_id=%s, provider_video_url=%s, status='processing' where id=%s",
        ("fixture-a0517e62", SOURCE_URL, generation))
    worker.video_archive.enqueue(generation, BUYER, SOURCE_URL)
    raise worker.TrendGenerationArchiving()


def load_run():
    return sql("select * from trend_runs where id=%s", (run_id,))[0]


async def run_worker():
    claimed = worker.finance.claim_run(worker_id=WORKER, lease_seconds=180, run_id=run_id)
    assert claimed["id"] == run_id
    with patch.object(worker, "execute_run", side_effect=synthetic_provider):
        await worker._with_lease(claimed, WORKER)
    pending = load_run()
    assert pending["status"] == "needs_reconciliation", pending["status"]
    print("Stock Trends Worker dispatched the synthetic task and enqueued its archive", flush=True)
    await asyncio.sleep(62)
    assert await worker.video_archive.run_once(WORKER), "Archive job was not claimable"
    history = worker.video_archive.get_history({"generation_id": generation, "user_id": BUYER})
    assert history.get("storage_path") == ARCHIVE and history["status"] == "completed"
    await worker._finish(load_run(), worker._version(claimed), history)
    finished = load_run()
    assert finished["status"] == "completed" and finished["reward_status"] == "none"
    assert int(finished["creator_reward_kopecks"]) == 0
    downloaded = Bucket("trend-beta-results").download(history["storage_path"])
    assert hashlib.sha256(downloaded).hexdigest() == DIGEST
    assert len(downloaded) == int(history["file_size_bytes"])
    print(f"run={run_id} generation={generation} bytes={len(downloaded)} sha256={DIGEST} reward_kopecks=0", flush=True)


from app.routers import trend_marketplace_api as routes
from app.services import workspace_auth

app = FastAPI()
routes.ROOT = Path(__file__).resolve().parents[1] / "production/timeweb/site"
os.environ["TREND_PUBLIC_ORIGIN"] = ORIGIN
ww._workspace_video_charge_spec = lambda **kwargs: {"tokens": 1}
ww._serialize_workspace_generation = lambda row: {"download_url": f"/api/workspace/history/{row['id']}/download"}
app.include_router(routes.router)
app.include_router(routes.page_router)

@app.get("/api/workspace/me")
def me(user=Depends(workspace_auth.get_current_workspace_user)):
    return {"user": user}


def archive_access(*, storage_path, fallback_url, expires_in):
    assert storage_path == ARCHIVE
    signed = Bucket("trend-beta-results").create_signed_url(storage_path, expires_in)
    target = signed.get("signedURL") or signed.get("signedUrl")
    assert target
    if target.startswith("/object/"):
        target = BASE + "/storage/v1" + target
    assert target.startswith(BASE + "/storage/v1/object/sign/")
    return {"download_url": target}


service = ModuleType("app.services.kling4_service")
service.workspace_job = lambda *_: None
sys.modules[service.__name__] = service
handlers = dict(Any=Any, Dict=Dict, Depends=Depends, HTTPException=HTTPException, StreamingResponse=StreamingResponse,
                get_current_workspace_user=workspace_auth.get_current_workspace_user, httpx=httpx, asyncio=asyncio, re=re,
                supabase=db, _WORKSPACE_VIDEO_GENERATIONS_TABLE="workspace_video_generations",
                _build_workspace_video_access_urls=archive_access, _storage_content_type_to_ext=lambda *_: "mp4")
source = Path(__file__).resolve().parents[1] / "app/routers/web_workspace_api.py"
wanted = {"workspace_history_download_item", "_proxy_workspace_video_download", "_workspace_video_download_filename"}
for node in ast.parse(source.read_text(encoding="utf-8")).body:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted:
        node.decorator_list = []
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), handlers)
app.add_api_route("/api/workspace/history/{generation_id}/download", handlers["workspace_history_download_item"], methods=["GET"])
app.mount("/", StaticFiles(directory=routes.ROOT, html=True))


def is_null(self, column, value):
    assert column == "deleted_at" and value == "null"
    self.filters.append((column, None))
    return self


def select_rows(self):
    query = f"select {self.columns} from public.{self.table}"
    if self.filters:
        query += " where " + " and ".join(column + (" is null" if value is None else " = %s") for column, value in self.filters)
    if self.ordering:
        query += " order by " + ",".join(self.ordering)
    if self.maximum is not None:
        query += f" limit {self.maximum}"
    return SimpleNamespace(data=sql(query, [value for _, value in self.filters if value is not None]))


Query.is_ = is_null
Query.execute = select_rows


def session(browser, identity):
    context = browser.new_context(accept_downloads=True)
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(ORIGIN + "/") else route.abort())
    if identity:
        value = workspace_auth.create_access_token(user={"workspace_user_id": identity, "telegram_user_id": identity})
        context.add_cookies([{"name": workspace_auth.WORKSPACE_SESSION_COOKIE_NAME, "value": value, "url": ORIGIN}])
    return context


server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=18765, access_log=False, log_level="warning"))
thread = Thread(target=server.run, daemon=True)
try:
    with patch.object(workspace_auth, "current_legal_acceptance_status", return_value={"complete": True}), \
         patch.object(worker.assets, "uuid4", return_value=UUID(ASSET)):
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        flags = httpx.get(f"{ORIGIN}/api/trends/config").json()
        assert all(flags.get(flag) is state for flag, state in
                   (("marketplace_enabled", True), ("creation_enabled", True),
                    ("rewards_enabled", False), ("payouts_enabled", False)))
        assert worker.finance.worker_state()["shared_workers_enabled"] is False
        detail = ORIGIN + "/trend/cloud-site-once-a0517e62"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for label, identity, expected in (("B", BUYER+1, 200), ("outsider", BUYER+2, 403)):
                with session(browser, identity) as context:
                    reply = context.request.get(detail)
                    assert reply.status == expected, (label, reply.status)
                    if label == "outsider":
                        assert context.request.post(f"{ORIGIN}/api/trends/{TREND}/run", data={}).status == 403
                    print(f"{label} site HTTP {reply.status}", flush=True)
            with session(browser, BUYER) as context:
                page = context.new_page()
                assert page.goto(detail, wait_until="domcontentloaded").status == 200
                field = page.locator(f'input[data-slot="{SLOT}"]')
                field.wait_for(timeout=12000)
                stream = io.BytesIO()
                Image.new("RGB", (32, 32), (48, 78, 104)).save(stream, "PNG")
                with page.expect_response(lambda r: r.url.endswith("/api/trends/assets"), timeout=35000) as uploaded:
                    field.set_input_files({"name": "input.png", "mimeType": "image/png", "buffer": stream.getvalue()})
                assert uploaded.value.ok, uploaded.value.text()
                assert uploaded.value.json()["id"] == ASSET
                with page.expect_response(lambda r: r.url.endswith(f"/api/trends/{TREND}/run"), timeout=35000) as queued:
                    page.locator("#tw-generate").click()
                assert queued.value.ok, queued.value.text()
                run = queued.value.json()
                run_id, generation = run["id"], run["generation_id"]
                print(f"Browser uploaded PNG and submitted stock API run={run_id} generation={generation}", flush=True)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(lambda: asyncio.run(run_worker())).result(timeout=145)
                page.locator("#tw-run-status .tw-success").wait_for(timeout=20000)
                path = f"/api/workspace/history/{generation}/download"
                with page.expect_download(timeout=25000) as download:
                    page.evaluate("""path => { const link = document.createElement('a'); link.href = path;
                        link.download = ''; document.body.append(link); link.click(); }""", path)
                content = Path(download.value.path()).read_bytes()
                assert len(content) == 50177 and hashlib.sha256(content).hexdigest() == DIGEST
                with session(browser, BUYER+1) as other:
                    assert other.request.get(ORIGIN+path).status == 404
                print(f"Browser downloaded {len(content)} bytes from Workspace; SHA-256 {DIGEST}; B denied HTTP 404", flush=True)
            browser.close()
finally:
    server.should_exit = True
    if thread.is_alive():
        thread.join(timeout=10)
    for bucket, key in (("trend-private", INPUT), ("trend-beta-results", ARCHIVE)):
        response = client.delete(f"/storage/v1/object/{bucket}/{key}")
        print(f"Storage cleanup HTTP {response.status_code}")
    client.post("/auth/v1/logout")
    client.close()

