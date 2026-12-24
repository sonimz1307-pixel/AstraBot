"""Run one synthetic Trend against the scoped cloud-staging database and Storage."""
import asyncio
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

BASE = "https://hdvxbqublximmgbmmybl.supabase.co"
TREND = "86314a0a-5850-4b0d-aade-163ae790fe01"
VERSION = "86314a0a-5850-4b0d-aade-163ae790fe02"
ASSET = "86314a0a-5850-4b0d-aade-163ae790fe03"
SLOT = "86314a0a-5850-4b0d-aade-163ae790fe04"
BUYER = 994800106002
WORKER = "staging-beta-worker-once"
KEY = "cloud-trends-once-86314a0a"
ARCHIVE = f"{BUYER}/qa-once-86314a0a.mp4"
INPUT = f"trends/{TREND}/versions/{VERSION}/input/{ASSET}.png"
DIGEST = "8f372189743b37ade9748ef402ebc5ca370db3baa01cfb552b695f1f86efce17"
SOURCE_URL = "http://127.0.0.1/qa-fixture/86314a0a.mp4"
os.environ["SUPABASE_URL"] = BASE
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
        return SimpleNamespace(data=rows[0]["data"])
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
    assert reply.status_code == 200 and hashlib.sha256(reply.content).hexdigest() == input_asset["sha256"]
    await on_task_id("fixture-86314a0a")
    sql("update workspace_video_generations set provider_task_id=%s, provider_video_url=%s, status='processing' where id=%s",
        ("fixture-86314a0a", SOURCE_URL, generation))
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


try:
    stream = io.BytesIO()
    Image.new("RGB", (32, 32), (48, 78, 104)).save(stream, "PNG")
    with patch.object(worker.assets, "uuid4", return_value=UUID(ASSET)):
        input_asset = worker.assets.upload_asset(stream.getvalue(), owner_id=BUYER, trend_id=TREND, version_id=VERSION,
                                                kind="input", result_type="image")
    assert input_asset["storage_key"] == INPUT
    run = worker.finance.start_run(buyer_user_id=BUYER, trend_id=TREND, trend_version_id=VERSION,
        base_tokens=1, expected_markup_tokens=0, max_total_tokens=1, idempotency_key=KEY,
        request_hash=KEY, input_assets={SLOT: [ASSET]})
    assert run.get("_created") and run["status"] == "reserved"
    run_id, generation = run["id"], run["generation_id"]
    print(f"Uploaded verified input; queued run={run_id} generation={generation}", flush=True)
    asyncio.run(run_worker())
finally:
    for bucket, key in (("trend-private", INPUT), ("trend-beta-results", ARCHIVE)):
        response = client.delete(f"/storage/v1/object/{bucket}/{key}")
        print(f"Storage cleanup HTTP {response.status_code}")
    client.post("/auth/v1/logout")
    client.close()
