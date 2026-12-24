"""Fixture-only cloud rehearsal, temporarily launched by the staging worker."""
import asyncio
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import psycopg

logging.basicConfig(level=logging.INFO)
LOG = logging.getLogger("workshop-cloud-worker-qa")
UID = "be81070b-50a3-4b0c-9f0d-29ff72f87a71"
SCHEMA = "workshop_cloud_worker_qa"
LEASE_SECONDS = 60
POLL_SECONDS = 20

def connect():
    return psycopg.connect(
        host="aws-1-eu-west-3.pooler.supabase.com", port=5432, dbname="postgres",
        user="workshop_cloud_worker_qa.hdvxbqublximmgbmmybl", password=os.environ["NABEX_WORKSHOP_CLOUD_QA_DB_PASSWORD"],
        sslmode="verify-full", sslrootcert=str(Path(__file__).with_name("supabase-prod-ca.crt")), connect_timeout=8
    )

def claim_run(**unused):
    with connect() as db:
        row = db.execute(
            "SELECT id FROM workshop_cloud_worker_qa.queue WHERE id=%s AND ready AND state='queued' FOR UPDATE SKIP LOCKED",
            (UID,)
        ).fetchone()
        if row:
            db.execute("UPDATE workshop_cloud_worker_qa.queue SET state='claimed',attempts=attempts+1 WHERE id=%s", (UID,))
    return {"id": UID} if row else None

def complete_fixture(run):
    assert run["id"] == UID
    with connect() as db:
        result = db.execute("UPDATE workshop_cloud_worker_qa.queue SET state='completed' WHERE id=%s AND state='claimed'", (UID,))
        if result.rowcount != 1:
            raise RuntimeError("Fixture state changed")
        db.execute("INSERT INTO workshop_cloud_worker_qa.history VALUES (%s,%s,%s)", (
            UID, "qa-v4/3675cf0b-fd08-4cb9-9d06-401f63a57f33/staging-beta-tabletop-pan.mp4",
            "300575dcc4e48cd3fcf8d53b9dcb31eec949832528a941b75118b9b308b77e93"))
    LOG.info("Synthetic fixture completed; no provider or billing invocation")

async def _with_lease(run, worker_id):
    await asyncio.to_thread(complete_fixture, run)

async def reconcile_completed(worker_id, **unused):
    return None

assets = SimpleNamespace(reconcile_uploads=lambda **unused: None)
finance = SimpleNamespace(worker_state=lambda: {"shared_workers_enabled": False},
                          release_rewards=lambda **unused: None, claim_run=claim_run)

async def _trend_loop(worker_id: str, *, once: bool = False) -> None:
    last_mode = None
    while True:
        try:
            state = await asyncio.to_thread(finance.worker_state)
            shared = state.get('shared_workers_enabled') is True
            if shared != last_mode:
                LOG.warning('Trend execution mode: %s', 'model_workers (maintenance only here)' if shared else 'legacy (awaiting SQL cutover)')
                last_mode = shared
            try:
                await asyncio.to_thread(assets.reconcile_uploads, limit=2)
            except Exception as exc:
                LOG.warning("Upload recovery deferred: %s", type(exc).__name__)
            await reconcile_completed(worker_id, execute_recovered=not shared)
            await asyncio.to_thread(finance.release_rewards, limit=100)
            run = None if shared else await asyncio.to_thread(finance.claim_run, worker_id=worker_id, lease_seconds=LEASE_SECONDS)
            if run:
                await _with_lease(run, worker_id)
            elif not once:
                await asyncio.sleep(POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.error("Trend worker iteration deferred: %s", type(exc).__name__)
            if not once:
                await asyncio.sleep(POLL_SECONDS)
            else:
                raise
        if once:
            return

if __name__ == "__main__":
    if not os.environ.get("NABEX_WORKSHOP_CLOUD_QA_DB_PASSWORD"):
        raise RuntimeError("Isolated database role is required")
    asyncio.run(_trend_loop("cloud-staging-fixture"))
