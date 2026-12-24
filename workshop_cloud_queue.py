"""Fixture-only PostgreSQL adapter for the isolated cloud release rehearsal."""
import os
from pathlib import Path
from uuid import UUID

import psycopg

ROOT = Path(__file__).resolve().parent
TEST_CARD = "1827d099-03c1-485f-bef2-43d7d240c2dd"
FIXTURES = {
    990000100003: ("40732cb6-de08-4dc7-b6da-04fb2a6194ea", "300575dcc4e48cd3fcf8d53b9dcb31eec949832528a941b75118b9b308b77e93"),
    990000100004: ("43ac8bf2-6805-4d82-95d2-e8891719cd72", "8f372189743b37ade9748ef402ebc5ca370db3baa01cfb552b695f1f86efce17"),
}


def connect(worker=False):
    role = "workshop_cloud_e2e_worker" if worker else "workshop_cloud_e2e_api"
    return psycopg.connect(
        host="aws-1-eu-west-3.pooler.supabase.com",
        port=5432,
        dbname="postgres",
        user=role + ".hdvxbqublximmgbmmybl",
        password=os.environ["NABEX_QA_QUEUE_PASSWORD"],
        sslmode="verify-full",
        sslrootcert=str(ROOT / "workshop-supabase-ca.crt"),
        connect_timeout=8,
    )


def enqueue(card, buyer, operation):
    if card != TEST_CARD or buyer not in FIXTURES:
        raise ValueError("Request outside the synthetic cohort")
    operation = str(UUID(operation))
    with connect() as db:
        db.execute(
            """INSERT INTO workshop_cloud_e2e.queue (id,buyer_id,state,ready)
               VALUES (%s,%s,'queued',true) ON CONFLICT (id) DO NOTHING""",
            (operation, buyer),
        )
        row = db.execute(
            "SELECT state FROM workshop_cloud_e2e.queue WHERE id=%s AND buyer_id=%s AND ready",
            (operation, buyer),
        ).fetchone()
    if not row:
        raise ValueError("Request conflicts with another fixture")
    return {"id": operation, "status": row[0], "synthetic": True, "total_tokens": 0}


def claim():
    with connect(worker=True) as db:
        row = db.execute(
            """SELECT id,buyer_id FROM workshop_cloud_e2e.queue
               WHERE ready AND state='queued' ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1"""
        ).fetchone()
        if row is None:
            return None
        db.execute("UPDATE workshop_cloud_e2e.queue SET state='claimed' WHERE id=%s", (row[0],))
    return {"id": str(row[0]), "buyer_user_id": row[1]}


def finish(run):
    generation_id, digest = FIXTURES[run["buyer_user_id"]]
    with connect(worker=True) as db:
        moved = db.execute(
            """UPDATE workshop_cloud_e2e.queue SET state='completed'
               WHERE id=%s AND state='claimed' AND buyer_id=%s""",
            (run["id"], run["buyer_user_id"]),
        )
        if moved.rowcount != 1:
            raise RuntimeError("Fixture was not claimed")
        db.execute(
            "INSERT INTO workshop_cloud_e2e.history VALUES (%s,%s,%s,%s)",
            (run["id"], run["buyer_user_id"], generation_id, digest),
        )
