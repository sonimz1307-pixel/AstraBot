"""Execute the candidate RPC bodies in a fresh CI database, without deployment guards."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

DOCS = Path(__file__).resolve().parents[2] / "docs"
DSN = os.getenv("NABEX_TEST_DSN")
CHARGE = "SELECT public.nabex_wan3_charge_once(%s,%s,%s,%s,%s,%s)"
REFUND = "SELECT public.nabex_seedance25_refund_once(%s,%s,%s,%s,%s,%s)"


@unittest.skipUnless(DSN and os.getenv("GITHUB_ACTIONS") == "true", "requires disposable PostgreSQL")
class KlingCandidatePostgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        params = conninfo_to_dict(DSN)
        if (params.get("host") not in ("localhost", "127.0.0.1")
                or params.get("dbname") != "nabex_test" or "hostaddr" in params
                or "service" in params):
            raise RuntimeError("Only local nabex_test supported")
        db = "test_kling_" + uuid4().hex
        admin = psycopg.connect(DSN, autocommit=True)
        cls.addClassCleanup(admin.close)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        cls.addClassCleanup(admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
        cls.dsn = make_conninfo(DSN, dbname=db, options="-c statement_timeout=10000")
        with psycopg.connect(cls.dsn) as c:
            c.execute("""
                CREATE TABLE public.bot_user_balance (
                    telegram_user_id bigint PRIMARY KEY, balance_tokens bigint NOT NULL,
                    updated_at timestamptz DEFAULT now());
                CREATE TABLE public.bot_balance_ledger (
                    id uuid PRIMARY KEY, telegram_user_id bigint NOT NULL,
                    delta_tokens integer NOT NULL, reason text NOT NULL,
                    ref_id uuid NOT NULL, meta jsonb, created_at timestamptz DEFAULT now());
            """)
            for name in ("NANO_BANANA_3_CHARGE", "KLING3_ATOMIC_REFUND"):
                source = (DOCS / (name + "_CANDIDATE.sql")).read_text(encoding="utf-8")
                if source.count("CREATE OR REPLACE FUNCTION") != 1 or source.count("$function$;") != 1:
                    raise ValueError("Expected one RPC per candidate")
                start = source.index("CREATE OR REPLACE FUNCTION")
                end = source.index("$function$;", start) + len("$function$;")
                c.execute(source[start:end])

    def setUp(self):
        self.c = psycopg.connect(self.dsn, autocommit=True)
        self.addCleanup(self.c.close)
        self.c.execute("TRUNCATE bot_user_balance, bot_balance_ledger")
        self.c.execute("INSERT INTO bot_user_balance VALUES (42,100,now())")
        self.ref = uuid4()
        self.meta = dict(provider="kie", model="Kling 3.0 - New", origin="telegram",
                         mode="text_to_video", kie_mode="std", duration=5,
                         wan3_job_id="test", wan3_queue_name="test_queue",
                         wan3_refund_reason="kling3_kie_refund", wan3_refund_tokens=12)

    def call(self, query, *, conn=None, uid=42, amount=12, meta=None, ledger=None):
        reason = "kling3_kie_create" if query == CHARGE else "kling3_kie_refund"
        args = (uid, amount, reason, self.ref, Jsonb(self.meta if meta is None else meta), ledger or uuid4())
        return (conn or self.c).execute(query, args).fetchone()[0]

    def state(self, balance, entries):
        self.assertEqual(self.c.execute(
            "SELECT balance_tokens, (SELECT count(*) FROM bot_balance_ledger) "
            "FROM bot_user_balance WHERE telegram_user_id=42").fetchone(), (balance, entries))

    def race(self, query):
        barrier = Barrier(4, timeout=10)

        def run(_):
            with psycopg.connect(self.dsn) as conn:
                barrier.wait()
                return self.call(query, conn=conn)

        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(run, range(4)))

    def test_concurrent_charge_and_refund(self):
        debits = self.race(CHARGE)
        self.assertEqual(sum(d["charged"] for d in debits), 1)
        self.assertEqual(sum(d["already_charged"] for d in debits), 3)
        self.assertEqual(len({d["ledger_id"] for d in debits}), 1)
        self.state(88, 1)
        self.assertEqual(sum(self.race(REFUND)), 1)
        self.state(100, 2)

    def test_wrong_job_or_refund(self):
        with self.assertRaisesRegex(psycopg.Error, "REFUND_SOURCE_MISSING"):
            self.call(REFUND)
        self.call(CHARGE)
        with self.assertRaisesRegex(psycopg.Error, "IDEMPOTENCY_CONFLICT"):
            self.call(CHARGE, meta=dict(self.meta, wan3_job_id="other"))
        for kwargs in (dict(uid=43), dict(amount=11), dict(meta={"provider": "other"})):
            with self.assertRaisesRegex(psycopg.Error, "REFUND_SOURCE"):
                self.call(REFUND, **kwargs)
        self.state(88, 1)

    def test_ledger_collision_rolls_back_balance(self):
        ledger = uuid4()
        self.call(CHARGE, ledger=ledger)
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.call(REFUND, ledger=ledger)
        self.ref = uuid4()
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.call(CHARGE, ledger=ledger)
        self.state(88, 1)

    def test_invalid_duration_and_insufficient_balance(self):
        with self.assertRaisesRegex(psycopg.Error, "KLING3_INVALID_METADATA"):
            self.call(CHARGE, meta=dict(self.meta, duration="5s"))
        with self.assertRaisesRegex(psycopg.Error, "INSUFFICIENT_BALANCE"):
            self.call(CHARGE, amount=101, meta=dict(self.meta, wan3_refund_tokens=101))
        self.state(100, 0)
