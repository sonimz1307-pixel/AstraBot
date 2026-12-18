"""Cross-system synthetic test: Redis Stream delivery -> guarded PostgreSQL commission.

Both stores are local disposable CI services. No NABEX credentials, Supabase,
Production payments, or external Redis/PostgreSQL endpoints are used.
"""
import os
import unittest
from pathlib import Path
from uuid import uuid4

os.environ.setdefault(
    "REDIS_URL",
    os.getenv("NABEX_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
)

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import queue_redis
from tests.test_partner_topup_idempotency_postgres import FIXTURE, MIGRATION


@unittest.skipUnless(
    os.getenv("NABEX_TEST_REDIS_URL") and os.getenv("NABEX_TEST_DSN"),
    "isolated Redis and PostgreSQL CI services are required",
)
class PartnerPaymentRedisPostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        suffix = uuid4().hex
        self.queue_name = f"partner_payment_e2e_{suffix}"
        self.job_id = f"partner_payment_job_{suffix}"
        self.payment_id = f"synthetic_e2e_payment_{suffix}"
        self.redis = await queue_redis.get_redis()
        self.stream = queue_redis._reliable_stream_key(self.queue_name)
        self.group = queue_redis._reliable_group_name(self.queue_name)

    async def asyncTearDown(self):
        try:
            await self.redis.delete(
                self.stream,
                queue_redis._reliable_state_key(self.queue_name, self.job_id),
                queue_redis._reliable_dedupe_key(self.queue_name, self.job_id),
            )
        finally:
            await queue_redis._reset_redis_client()

    def _create_disposable_database(self):
        admin_dsn = os.environ["NABEX_TEST_DSN"]
        params = conninfo_to_dict(admin_dsn)
        database_name = "partner_e2e_" + uuid4().hex[:12]
        test_params = dict(params)
        test_params["dbname"] = database_name
        test_dsn = make_conninfo(**test_params)

        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute("""
                DO $roles$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon NOLOGIN; END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role NOLOGIN; END IF;
                END;
                $roles$;
            """)
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))

        try:
            with psycopg.connect(test_dsn, autocommit=True) as conn:
                conn.execute(FIXTURE, prepare=False)
                conn.execute(MIGRATION.read_text(encoding="utf-8"), prepare=False)
            return admin_dsn, database_name, test_dsn
        except Exception:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name)))
            raise

    async def test_stream_redelivery_keeps_payment_identity_and_credits_commission_once(self):
        admin_dsn, database_name, test_dsn = self._create_disposable_database()
        try:
            job = {
                "job_id": self.job_id,
                "kind": "partner_topup",
                "source_payment_id": self.payment_id,
                "payment_amount_rub": "1250.00",
                "purchased_tokens": 1000,
                "payment_provider": "synthetic",
                "referred_user_id": 70001,
            }
            await queue_redis.enqueue_reliable_job(job, queue_name=self.queue_name)

            delivered = await queue_redis.dequeue_reliable_job(
                queue_name=self.queue_name,
                consumer_name="synthetic-payment-worker",
                timeout_sec=1,
                stale_after_sec=0,
            )
            self.assertIsNotNone(delivered)
            self.assertEqual(delivered["source_payment_id"], self.payment_id)

            # Simulate the worker crash window: the database commit succeeds,
            # but Redis ACK is delayed and the same payment is delivered again.
            def apply_commission(delivery):
                with psycopg.connect(test_dsn, autocommit=True) as conn:
                    return conn.execute(
                        """
                        SELECT public.partner_apply_topup_commission_guarded(
                            %s, %s, %s, %s, %s, %s::jsonb
                        )
                        """,
                        (
                            delivery["referred_user_id"],
                            delivery["source_payment_id"],
                            delivery["payment_amount_rub"],
                            delivery["purchased_tokens"],
                            delivery["payment_provider"],
                            "{}",
                        ),
                    ).fetchone()[0]

            first = apply_commission(delivered)
            replay = apply_commission(delivered)
            self.assertTrue(first["ok"])
            self.assertTrue(replay["ok"])
            self.assertTrue(replay["duplicate"])
            self.assertEqual(first["commission_id"], replay["commission_id"])

            with psycopg.connect(test_dsn) as conn:
                commission_count = conn.execute(
                    "SELECT count(*) FROM public.partner_commissions WHERE source_payment_id=%s",
                    (self.payment_id,),
                ).fetchone()[0]
                balance = conn.execute(
                    "SELECT earned_total_rub, available_balance_rub "
                    "FROM public.partner_balances WHERE partner_user_id=97001"
                ).fetchone()

            self.assertEqual(commission_count, 1)
            self.assertEqual(tuple(map(str, balance)), ("125.00", "125.00"))

            # Mark completion and ACK only after the idempotent database result
            # has been verified, mirroring the worker's commit-before-ACK order.
            await queue_redis.set_reliable_job_state(
                queue_name=self.queue_name,
                job_id=self.job_id,
                updates={"terminal": "completed", "phase": "completed"},
                ttl_sec=3600,
            )
            self.assertTrue(
                await queue_redis.ack_reliable_job(
                    queue_name=self.queue_name,
                    job=delivered,
                )
            )
            pending = await self.redis.xpending(self.stream, self.group)
            self.assertEqual(pending["pending"], 0)
        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname=%s AND pid <> pg_backend_pid()",
                    (database_name,),
                )
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name))
                )


if __name__ == "__main__":
    unittest.main()
