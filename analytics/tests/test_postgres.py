import json
import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5
from analytics.financial_reconciliation import reconcile_selected_cash_statement
from analytics.model_profitability_reader import read_selected_model_profitability
from analytics.mcp_server import query
from analytics.provider_cost_reconciliation import reconcile_imported_provider_costs
from analytics.tbank_receipts import reconcile_tbank_receipts
from analytics.tbank_settlement_export import load_tbank_settlement_debits
from analytics.token_revenue_reconciliation import reconcile_token_revenue, reconcile_yookassa_token_revenue
from analytics.yookassa_cash_reconciliation import reconcile_yookassa_cash

@unittest.skipUnless(os.getenv("NABEX_TEST_DSN"), "Requires disposable CI database")
class PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from analytics.staging_bootstrap import TBANK_SOURCE_FIXTURE
        cls.connect = staticmethod(lambda: psycopg.connect(os.environ["NABEX_TEST_DSN"]))
        with cls.connect() as c:
            # Supabase role names used by SQL grants; create them only in the
            # disposable CI database so local PostgreSQL integration matches
            # the target role model without touching Supabase.
            c.execute("""
            DO $$ BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon NOLOGIN; END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN CREATE ROLE service_role NOLOGIN; END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analytics_evidence_ingest') THEN CREATE ROLE analytics_evidence_ingest NOLOGIN; END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analytics_financial_ingest') THEN CREATE ROLE analytics_financial_ingest NOLOGIN; END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nabex_analytics_mcp') THEN CREATE ROLE nabex_analytics_mcp NOLOGIN; END IF;
            END $$;
            """)
            c.execute("""CREATE TABLE bot_users(telegram_user_id bigint);
            CREATE TABLE workspace_accounts(id bigint, telegram_user_id bigint);
            CREATE TABLE bot_balance_ledger(id bigint PRIMARY KEY, created_at timestamptz,
                delta_tokens integer, reason text, meta jsonb, ref_id text);
            CREATE TABLE free_usage_events(id bigserial PRIMARY KEY, created_at timestamptz,status text, user_id bigint, telegram_user_id bigint, workspace_account_id bigint);
            INSERT INTO bot_users VALUES (1),(2);
            INSERT INTO workspace_accounts VALUES (1,1),(2,NULL);
            INSERT INTO bot_balance_ledger VALUES
            (1,'2026-01-01 12:00Z',5,'yookassa_topup','{"payment_id":"p1","amount_rub":60}',NULL),
            (2,'2026-01-01 12:01Z',5,'yookassa_topup','{"payment_id":"p1","amount_rub":60}',NULL),
            (3,'2026-01-01 12:02Z',-2,'seedance','{"provider_cost_usd":"0.2"}',NULL),
            (4,'2026-01-01 12:03Z',2,'admin_generation_refund','{}',NULL),
            (5,'2026-01-01 12:04Z',5,'yookassa_topup','{"payment_id":"p2","amount_rub":100}',NULL),
            (6,'2026-01-01 12:05Z',5,'yookassa_topup','{"payment_id":"p2","amount_rub":110}',NULL),
            (7,'2026-01-01 12:06Z',5,'yookassa_topup','{"payment_id":"collision","amount_rub":15}',NULL),
            (8,'2026-01-01 12:07Z',5,'yookassa_topup','{"ref_tag":"collision","amount_rub":25}',NULL);
            ALTER TABLE bot_balance_ledger ADD COLUMN telegram_user_id bigint;
            CREATE TABLE bot_user_balance (telegram_user_id bigint PRIMARY KEY, balance_tokens integer);
            CREATE TABLE yookassa_payment_intents (
                payment_id text PRIMARY KEY, user_id bigint, tokens integer, amount_rub numeric,
                state text, provider_status text, payment_type text, metadata jsonb
            );
            """)
            c.execute(TBANK_SOURCE_FIXTURE)
        with cls.connect() as c:
            c.autocommit = True
            for path in sorted((Path(__file__).resolve().parents[1]/"sql").glob("*.sql")):
                c.execute(path.read_text())
            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount,
                     currency, provider_created_at)
                VALUES ('refund-ci-1', 'payment-ci-1', 'new', '1485446', 'succeeded',
                        25.00, 100.00, 'RUB', '2026-01-01T10:00:00Z')
            """)
            c.execute("GRANT USAGE ON SCHEMA nabex_analytics TO analytics_financial_ingest; GRANT EXECUTE ON FUNCTION nabex_analytics.persist_financial_import_entry(text, text, text, text, jsonb) TO analytics_financial_ingest")
            c.execute("""
                CREATE ROLE analytics_test_reader NOLOGIN;
                GRANT USAGE ON SCHEMA nabex_analytics TO analytics_test_reader;
                GRANT SELECT ON nabex_analytics.client_totals,
                    nabex_analytics.daily_payment_ledger, nabex_analytics.daily_free_usage,
                    nabex_analytics.daily_revenue, nabex_analytics.daily_paid_generations,
                    nabex_analytics.daily_payment_reconciliation, nabex_analytics.daily_token_refunds,
                    nabex_analytics.daily_provider_estimates, nabex_analytics.daily_cash_refunds,
                    nabex_analytics.daily_provider_evidence, nabex_analytics.daily_provider_usage,
                    nabex_analytics.daily_provider_usage_cost_estimate
                    TO analytics_test_reader
            """)
            c.execute("GRANT SELECT ON nabex_analytics.daily_tbank_receipts TO analytics_test_reader")
            c.execute("CREATE ROLE analytics_ledger_reader NOLOGIN; GRANT SELECT (ref_id, reason, delta_tokens, meta, created_at, telegram_user_id) ON public.bot_balance_ledger TO analytics_ledger_reader; GRANT USAGE ON SCHEMA nabex_analytics TO analytics_evidence_ingest; GRANT EXECUTE ON FUNCTION nabex_analytics.persist_provider_generation_evidence(text, text, text, text, text, text, timestamptz, text, timestamptz, text) TO analytics_evidence_ingest; GRANT EXECUTE ON FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(text, text, text, numeric, text, text, timestamptz, text) TO analytics_evidence_ingest")
    def test_balance_merge_preflight_reports_missing_and_deployed_overloads(self):
        from psycopg.rows import dict_row

        path = Path(__file__).resolve().parents[1] / "balance_merge_contract_preflight.sql"
        audit = path.read_text(encoding="utf-8")
        with self.connect() as connection, connection.transaction(force_rollback=True):
            with connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute("CREATE SCHEMA balance_merge_fixture")
                cursor.execute("""
                    CREATE FUNCTION balance_merge_fixture.nabex_balance_merge(p_source bigint)
                    RETURNS bigint LANGUAGE sql AS 'SELECT p_source'
                """)
                cursor.execute(audit)
                missing = cursor.fetchall()
                self.assertEqual(len(missing), 1)
                self.assertEqual(missing[0]["status"], "MISSING")
                self.assertIsNone(missing[0]["function_definition"])

                cursor.execute("""
                    CREATE FUNCTION public.nabex_balance_merge(p_source bigint, p_target bigint, p_ref_id uuid)
                    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
                    AS $$ BEGIN RAISE EXCEPTION 'audit must not invoke the RPC'; END; $$;
                    REVOKE EXECUTE ON FUNCTION public.nabex_balance_merge(bigint, bigint, uuid) FROM PUBLIC;
                    GRANT EXECUTE ON FUNCTION public.nabex_balance_merge(bigint, bigint, uuid) TO service_role;
                    CREATE FUNCTION public.nabex_balance_merge(p_source text)
                    RETURNS text LANGUAGE sql AS 'SELECT p_source';
                """)
                cursor.execute(audit)
                found = {row["arguments"]: row for row in cursor.fetchall()}

        restricted = found["p_source bigint, p_target bigint, p_ref_id uuid"]
        self.assertEqual(restricted["status"], "FOUND")
        self.assertEqual(restricted["result_type"], "jsonb")
        self.assertTrue(restricted["security_definer"])
        self.assertEqual(restricted["search_path_setting"], "search_path=pg_catalog")
        self.assertFalse(restricted["public_execute_granted"])
        self.assertTrue(restricted["role_can_execute"]["service_role"])
        self.assertFalse(restricted["role_can_execute"]["anon"])
        self.assertFalse(restricted["role_can_execute"]["nabex_analytics_mcp"])
        self.assertIn("audit must not invoke the RPC", restricted["function_definition"])
        self.assertTrue(found["p_source text"]["public_execute_granted"])

    def test_query_budget_rejects_repeated_and_overlapping_periods(self):
        import hashlib
        fingerprint = hashlib.sha256(b"query-budget-overlap-test").digest()
        with self.connect() as c:
            first = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "payments", "2026-01-01", "2026-01-08"),
            ).fetchone()[0]
            cross_metric_overlap = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "revenue", "2026-01-07", "2026-01-10"),
            ).fetchone()[0]
            same_metric_overlap = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "payments", "2026-01-07", "2026-01-10"),
            ).fetchone()[0]
            adjacent = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "payments", "2026-01-08", "2026-01-09"),
            ).fetchone()[0]
            client_snapshot = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, NULL, NULL)",
                (fingerprint, "clients"),
            ).fetchone()[0]
            repeated_snapshot = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, NULL, NULL)",
                (fingerprint, "clients"),
            ).fetchone()[0]
        self.assertTrue(first)
        self.assertFalse(cross_metric_overlap)
        self.assertFalse(same_metric_overlap)
        self.assertTrue(adjacent)
        self.assertTrue(client_snapshot)
        self.assertFalse(repeated_snapshot)

    def test_query_budget_accepts_provider_usage_and_tbank_metrics(self):
        import hashlib
        fingerprint = hashlib.sha256(b"query-budget-provider-usage").digest()
        with self.connect() as c:
            allowed = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "provider_usage", "2026-02-01", "2026-02-02"),
            ).fetchone()[0]
            tbank_allowed = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "tbank_receipts", "2026-02-02", "2026-02-03"),
            ).fetchone()[0]
        self.assertTrue(allowed)
        self.assertTrue(tbank_allowed)

    def test_query_budget_is_isolated_between_administrators(self):
        import hashlib
        admin_a = hashlib.sha256(b"admin-a-subject").digest()
        admin_b = hashlib.sha256(b"admin-b-subject").digest()
        with self.connect() as c:
            first_a = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (admin_a, "payments", "2026-05-01", "2026-05-08"),
            ).fetchone()[0]
            first_b = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (admin_b, "payments", "2026-05-01", "2026-05-08"),
            ).fetchone()[0]
            repeated_a = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (admin_a, "payments", "2026-05-01", "2026-05-08"),
            ).fetchone()[0]
        self.assertTrue(first_a)
        self.assertTrue(first_b)
        self.assertFalse(repeated_a)

    def test_query_budget_limits_client_snapshot_and_persists_across_connections(self):
        import hashlib
        fingerprint = hashlib.sha256(b"query-budget-client-snapshot-test").digest()
        with self.connect() as c:
            first = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, NULL, NULL)",
                (fingerprint, "clients"),
            ).fetchone()[0]
        with self.connect() as c:
            repeated = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, NULL, NULL)",
                (fingerprint, "clients"),
            ).fetchone()[0]
        self.assertTrue(first)
        self.assertFalse(repeated)

    def test_query_budget_enforces_rolling_twenty_request_limit(self):
        import hashlib
        fingerprint = hashlib.sha256(b"query-budget-daily-limit-test").digest()
        accepted = []
        with self.connect() as c:
            for day in range(1, 22):
                accepted.append(c.execute(
                    "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                    (fingerprint, "payments", f"2026-02-{day:02d}", f"2026-02-{day+1:02d}"),
                ).fetchone()[0])
        self.assertEqual(sum(accepted), 20)
        self.assertFalse(accepted[-1])

    def test_query_budget_serializes_concurrent_overlapping_requests(self):
        import hashlib
        from concurrent.futures import ThreadPoolExecutor
        fingerprint = hashlib.sha256(b"query-budget-concurrent-test").digest()

        def attempt(_):
            with self.connect() as c:
                return c.execute(
                    "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                    (fingerprint, "paid_generations", "2026-03-01", "2026-03-08"),
                ).fetchone()[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(8)))
        self.assertEqual(sum(outcomes), 1)

    def test_query_budget_function_is_callable_only_by_dedicated_mcp_role(self):
        import hashlib
        fingerprint = hashlib.sha256(b"query-budget-role-permission-test").digest()
        with self.connect() as c:
            c.execute("SET ROLE anon")
            with self.assertRaises(Exception):
                c.execute(
                    "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                    (fingerprint, "payments", "2026-04-01", "2026-04-02"),
                )
            c.rollback()
            c.execute("RESET ROLE")
            c.execute("SET ROLE nabex_analytics_mcp")
            allowed = c.execute(
                "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                (fingerprint, "payments", "2026-04-01", "2026-04-02"),
            ).fetchone()[0]
            self.assertTrue(allowed)

    def test_mcp_role_can_read_aggregate_views_but_not_base_financial_tables(self):
        with self.connect() as c:
            c.execute("SET ROLE nabex_analytics_mcp")
            aggregate = c.execute(
                "SELECT count(*) FROM nabex_analytics.client_totals"
            ).fetchone()[0]
            self.assertIsInstance(aggregate, int)
            with self.assertRaises(Exception):
                c.execute("SELECT * FROM public.bot_balance_ledger LIMIT 1")
            c.rollback()

    def test_remote_mcp_enforces_scope_cohorts_and_persistent_budget_with_postgres(self):
        from datetime import timedelta
        from secrets import token_urlsafe
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        import jwt
        import psycopg
        from cryptography.hazmat.primitives.asymmetric import rsa
        from psycopg.conninfo import make_conninfo
        from psycopg.sql import Literal, SQL
        from starlette.testclient import TestClient

        from analytics.remote_mcp import SCOPE, Verifier, _mcp_database_connection, build_server

        def reset_mcp_role():
            with self.connect() as c:
                c.execute("ALTER ROLE nabex_analytics_mcp NOLOGIN INHERIT PASSWORD NULL")

        self.addCleanup(reset_mcp_role)
        password = token_urlsafe(24)
        with self.connect() as c:
            c.execute(SQL("ALTER ROLE nabex_analytics_mcp LOGIN NOINHERIT PASSWORD {}").format(Literal(password)))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT 22000 + n, '2026-07-09 10:00Z'::timestamptz, -1,
                       CASE WHEN n <= 5 THEN 'seedance25_video' ELSE 'kling3_kie_create' END,
                       CASE WHEN n <= 10 THEN '{"provider_cost_usd":"0.2"}'::jsonb
                            ELSE '{}'::jsonb END,
                       'remote-mcp-ci-' || n,
                       CASE WHEN n BETWEEN 6 AND 10 THEN 840100 ELSE 840100 + n END
                  FROM generate_series(1, 14) AS fixture(n)
            """)

        with patch.dict(os.environ, {"NABEX_ANALYTICS_MCP_DSN": os.environ["NABEX_TEST_DSN"]}):
            with self.assertRaisesRegex(RuntimeError, "dedicated login"):
                _mcp_database_connection()

        mcp_dsn = make_conninfo(
            os.environ["NABEX_TEST_DSN"], user="nabex_analytics_mcp", password=password
        )
        issuer = "https://auth.example.test/"
        resource = "https://analytics.example.test/mcp"
        verifier = Verifier(
            issuer, resource, issuer + "jwks", allowed_client_ids={"nabex-test-client"},
            required_role="nabex_admin", allowed_org_ids={"org_nabex"},
        )
        signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        verifier.keys = Mock()
        verifier.keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=signing_key.public_key())
        claims = {
            "iss": issuer, "aud": resource, "sub": "postgres-mcp-integration-admin",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "client_id": "nabex-test-client", "roles": ["nabex_admin"], "org_id": "org_nabex",
        }
        token = jwt.encode({**claims, "scope": SCOPE}, signing_key, algorithm="RS256")
        wrong_scope = jwt.encode({**claims, "scope": "profile"}, signing_key, algorithm="RS256")
        member_token = jwt.encode(
            {**claims, "scope": SCOPE, "roles": ["member"]}, signing_key, algorithm="RS256",
        )
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-03-26"}
        server = build_server(issuer, resource, verifier)
        body = {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "get_metrics", "arguments": {
                "metric": "provider_estimates", "start": "2026-07-09", "end": "2026-07-10",
            }},
        }

        env = {
            "NABEX_ANALYTICS_MCP_DSN": mcp_dsn,
            "NABEX_ANALYTICS_SUBJECT_HMAC_KEY": "fixture-key-" * 3,
        }
        with patch.dict(os.environ, env), patch("psycopg.connect", wraps=psycopg.connect) as connect:
            with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
                for case, denied_token in (("wrong scope", wrong_scope), ("member role", member_token)):
                    with self.subTest(case=case):
                        denied = client.post(
                            "/mcp", json=body, headers={**headers, "Authorization": f"Bearer {denied_token}"},
                        )
                        self.assertEqual(denied.status_code, 401)
                        connect.assert_not_called()

                authorized = {**headers, "Authorization": f"Bearer {token}"}
                initialized = client.post("/mcp", headers=authorized, json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                               "clientInfo": {"name": "postgres-ci", "version": "1"}},
                })
                self.assertEqual(initialized.status_code, 200)
                response = client.post("/mcp", json=body, headers=authorized)
                self.assertEqual(response.status_code, 200)
                rows = response.json()["result"]["structuredContent"]["result"]
                self.assertEqual([row["model"] for row in rows], ["Seedance 2.5"])
                self.assertEqual(Decimal(rows[0]["estimated_provider_usd"]), Decimal("1.0"))
                self.assertNotIn("priced_distinct_customers", rows[0])
                self.assertEqual(connect.call_count, 2)

                repeated = client.post("/mcp", json={**body, "id": 3}, headers=authorized)
                self.assertEqual(repeated.status_code, 200)
                self.assertTrue(repeated.json()["result"].get("isError", False))
                self.assertEqual(connect.call_count, 3)

    @unittest.skipUnless(os.getenv("NABEX_TEST_REDIS_URL"), "Requires disposable Redis")
    def test_nb3_redis_to_postgres_replay_and_owner(self):
        import asyncio
        from redis.asyncio import Redis
        from analytics.provider_evidence_reconciliation import ingest_provider_snapshot_from_redis

        ref = str(uuid5(NAMESPACE_URL, self._testMethodName))
        observed = "2026-02-17T10:01:00Z"
        job = {
            "generation_id": ref, "job_id": ref, "billing_user_id": 42,
            "provider": "nano_banana_3", "model": "nano-banana-3",
            "kind": "workspace_image_run", "resolution": "4K",
            "charge_ref_id": ref, "charge_reason": "nano_banana_3",
            "charge_tokens": 5, "charge_fingerprint": "a" * 64,
        }
        usage = {
            "provider": "kie", "model": job["model"], "resolution": job["resolution"],
            "provider_task_id": "nb3-" + ref, "status": "success",
            "credits_consumed": "4.5", "usage_unit": "kie_credit",
            "source": "kie_jobs_recordInfo", "observed_at": observed,
        }
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES (99048, '2026-02-17 10:00Z', -5, 'nano_banana_3', %s, %s, 42)
            """, (json.dumps({
                "provider": "kie", "model": job["model"], "origin": "workspace_image",
                "resolution": job["resolution"], "request_fingerprint": job["charge_fingerprint"],
            }), ref))

        async def reconcile():
            async with Redis.from_url(os.environ["NABEX_TEST_REDIS_URL"]) as redis:
                submission_key = "astrabot:nb3:submission:" + ref
                usage_key = "astrabot:nb3:provider_usage:" + ref
                self.assertTrue(await redis.set(submission_key, "terminal", nx=True, ex=120))
                self.assertTrue(await redis.set(usage_key, json.dumps(usage), nx=True, ex=120))
                try:
                    with self.connect() as ledger, self.connect() as writer:
                        ledger.execute("SET ROLE analytics_ledger_reader")
                        ledger.commit()
                        writer.execute("SET ROLE analytics_evidence_ingest")
                        writer.commit()

                        async def collect(snapshot):
                            return await ingest_provider_snapshot_from_redis(
                                writer, ledger, redis, route="nano_banana_3",
                                queue_name="workspace_nano_banana3", job=snapshot, observed_at=observed,
                            )

                        with self.assertRaisesRegex(ValueError, "owner"):
                            await collect(dict(job, billing_user_id=43))
                        for expected in (True, False):
                            result = await collect(job)
                            self.assertIs(result["inserted"], expected)
                            self.assertIs(result["usage_inserted"], expected)
                            self.assertIsNone(result["provider_cost_rub"])
                finally:
                    await redis.delete(submission_key, usage_key)

        asyncio.run(reconcile())
        rows = query("provider_usage", "2026-02-17", "2026-02-18", connect=self.reader)
        row = next(item for item in rows if item["model"] == job["model"])
        self.assertEqual(row["total_usage"], Decimal("4.5"))
        self.assertEqual(row["estimated_cost_usd_list_rate"], Decimal("0.0225"))

    def test_provider_usage_metric_exposes_kie_list_rate_estimate(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (99001, '2026-12-12 10:00Z', -5, 'nano_banana_3',
                     '{"provider":"kie","model":"nano-banana-3","origin":"workspace_image",
                       "resolution":"2K","request_fingerprint":"nb3-ci-fingerprint"}',
                     'nb3-ci-charge', 1)
            """)
            c.execute("""
                SELECT nabex_analytics.persist_provider_generation_evidence(
                    'kie', 'nano-banana-3', 'nb3-ci-task', 'nb3-ci-generation',
                    'nb3-ci-charge', 'nano_banana_3',
                    '2026-12-12 10:00Z', 'success', '2026-12-12 10:01Z',
                    'kie_jobs_recordInfo'
                )
            """)
            c.execute("""
                SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    'kie', 'nano-banana-3', 'nb3-ci-task', 6,
                    'kie_credit', '2K', '2026-12-12 10:01Z',
                    'kie_jobs_recordInfo'
                )
            """)
        rows = query("provider_usage", "2026-12-12", "2026-12-13", connect=self.reader)
        row = next(item for item in rows if item["model"] == "nano-banana-3")
        self.assertEqual(row["total_usage"], Decimal("6"))
        self.assertEqual(row["estimated_cost_usd_list_rate"], Decimal("0.03"))
        self.assertEqual(row["list_rate_usd_per_credit"], Decimal("0.005"))
        self.assertEqual(row["list_rate_snapshot_date"].isoformat(), "2026-12-12")
        self.assertEqual(row["usage_unit"], "kie_credit")

    def reader(self):
        c = self.connect()
        c.execute("SET ROLE analytics_test_reader")
        c.commit()
        return c
    def metric(self, name):
        return query(name,"2026-01-01","2026-01-02",connect=self.reader)[0]
    def test_clients(self):
        self.assertEqual(query("clients",connect=self.reader)[0]["unique_clients"],3)
    def test_duplicates(self):
        row=self.metric("payment_reconciliation")
        self.assertEqual(row["duplicate_rows"],3)
        self.assertEqual(row["conflicting_amount_keys"],1)
        self.assertEqual(row["unresolved_amount_keys"],2)
        self.assertEqual(row["deduplicated_recorded_rub"],100)

    def test_revenue_deduplicates_duplicate_payment_ledger_rows(self):
        row = self.metric("revenue")
        # p1 is deduplicated; p2 has conflicting amounts and is excluded;
        # payment_id and ref_tag with identical text remain separate identities.
        self.assertEqual(row["ledger_entries"], 5)
        self.assertEqual(row["recorded_rub"], Decimal("100"))
        self.assertEqual(row["unknown_amount_entries"], 2)

    def test_tbank_receipts_validate_orders_and_exact_kopecks(self):
        topup, subscription, pending = [f"00000000-0000-4000-8000-00000000000{i}" for i in (1, 2, 3)]
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.nabex_tbank_orders VALUES
                    (%s, 'test-terminal-a', '41001', 19401, 12501, 10, NULL, 'applied', '2026-06-03 21:00Z'),
                    (%s, 'test-terminal-b', '41001', 19402, 24999, 20, 'spark', 'applied', '2026-06-04 10:00Z'),
                    (%s, 'test-terminal-a', '41002', 19401, 12501, 10, NULL, 'pending', NULL)
                """, (topup, subscription, pending))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT ledger_id, '2026-06-04 10:00Z'::timestamptz, sale.tokens, reason,
                       jsonb_build_object('provider', 'tbank', 'order_id', sale.id,
                                          'payment_id', sale.bank_payment_id,
                                          'amount_rub', sale.amount_kopecks / 100.0),
                       sale.id::text, sale.user_id
                  FROM (VALUES (%s::uuid, 194001, 'tbank_topup'),
                               (%s::uuid, 194002, 'tbank_subscription')) fixture(order_id, ledger_id, reason)
                  JOIN public.nabex_tbank_orders sale ON sale.id = fixture.order_id
                """, (topup, subscription))
            c.commit()
            result = reconcile_tbank_receipts(c, order_ids=["tb-" + topup, subscription])
            self.assertEqual(result, {
                "payment_count": 2, "topup_count": 1, "subscription_count": 1,
                "gross_receipts_rub": Decimal("375.00"),
            })
            self.assertEqual(reconcile_tbank_receipts(c, order_ids=[topup])["gross_receipts_rub"],
                             Decimal("125.01"))
            self.assertEqual(query("tbank_receipts", "2026-06-04", "2026-06-05", connect=self.reader), [{
                "day_msk": datetime(2026, 6, 4).date(), "payment_count": 2,
                "gross_receipts_rub": Decimal("375.00"), "distinct_customers": 2,
            }])
            bank_order = "nbx-" + topup.replace("-", "")
            header = "entry_id,order_id,bank_payment_id,source_ref,currency,amount_kopecks\n"
            with TemporaryDirectory() as folder:
                root = Path(folder)
                register = root / "register.csv"
                register.write_text(
                    "test;report;merchant;fixture;reference\n"
                    "Номер заказа;Payment ID;Дата перечисления;Сумма операции (руб.);Комиссия Банка (руб.);"
                    "Комиссия за фискализацию/услуги Агента ТСП (руб.);К перечислению (руб.);Тип операции\n"
                    f"{bank_order};41001;04.06.2026;125.01;3.75;0.25;121.01;Debit\n", encoding="cp1251",
                )
                registered = load_tbank_settlement_debits(c, [register])
                self.assertEqual(registered["gross_receipts_rub"], Decimal("125.01"))
                self.assertEqual(registered["bank_fees_rub"], Decimal("3.75"))
                self.assertEqual(registered["fiscalization_agent_fees_rub"], Decimal("0.25"))
                self.assertEqual(registered["listed_transfer_rub"], Decimal("121.01"))
                raw_report = reconcile_selected_cash_statement(c, c, tbank_settlement_paths=[register])
                self.assertIsNone(raw_report["receipts"])
                self.assertIsNone(raw_report["payment_fees"])
                self.assertEqual(raw_report["recorded_cash_by_processor"]["tbank"]["receipts"], Decimal("125.01"))
                self.assertEqual(raw_report["tbank_register"], registered)
                self.assertIsNone(raw_report["net_receipts"])
                (root / "refunds.csv").write_text(
                    header + f"refund-1,{bank_order},41001,test-tbank-refund,RUB,2501\n", encoding="utf-8-sig",
                )
                (root / "fees.csv").write_text(
                    header + f"fee-1,{bank_order},41001,test-tbank-fee-1,RUB,500\n"
                    f"fee-2,{subscription},41001,test-tbank-fee-2,RUB,0\n", encoding="utf-8",
                )
                manifest = root / "settlement.json"
                manifest.write_text(json.dumps({
                    "order_ids": [topup, subscription], "refund_files": ["refunds.csv"], "fee_files": ["fees.csv"],
                    "expected_refund_ids": ["refund-1"], "expected_fee_ids": ["fee-1", "fee-2"],
                }), encoding="utf-8")
                result = reconcile_selected_cash_statement(c, c, tbank_manifest_path=manifest)
                with self.assertRaisesRegex(ValueError, "verified absence of cash refunds"):
                    reconcile_token_revenue(c, generation_entries=[], replay_full_history=True,
                                            tbank_manifest_path=manifest)
                manifest.write_text(json.dumps({"order_ids": [topup]}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "verified absence of cash refunds"):
                    reconcile_token_revenue(c, generation_entries=[], replay_full_history=True,
                                            tbank_manifest_path=manifest)
                manifest.write_text(json.dumps({"order_ids": [subscription], "expected_refund_ids": []}),
                                    encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "subscriptions require separate"):
                    reconcile_token_revenue(c, generation_entries=[], replay_full_history=True,
                                            tbank_manifest_path=manifest)

                # The T-Bank payment identifier can coincide with a legacy identifier;
                # the individual credited lots are still separate in the ledger.
                legacy_id = "41001"
                legacy_ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{legacy_id}"))
                c.execute("""
                    INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 19401, 5, 25.00, 'applied', 'succeeded', 'topup')
                    """, (legacy_id,))
                c.execute("INSERT INTO public.bot_user_balance VALUES (19401, 0)")
                c.execute("""
                    INSERT INTO public.bot_balance_ledger
                        (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                    VALUES
                        (194004, '2026-06-04 09:00Z', 5, 'yookassa_topup',
                         jsonb_build_object('payment_id', %s::text), %s, 19401),
                        (194005, '2026-06-04 11:00Z', -15, 'seedance25_video', '{}', 'tbank-mixed-charge', 19401)
                    """, (legacy_id, legacy_ref))
                c.commit()
                manifest.write_text(json.dumps({"order_ids": [topup], "expected_refund_ids": []}), encoding="utf-8")
                selection = dict(payment_ids=[legacy_id], tbank_manifest_path=manifest, generation_entries=[dict(
                    charge_ref="tbank-mixed-charge", charge_reason="seedance25_video", status="success", model="Seedance",
                )])
                fifo = reconcile_token_revenue(c, replay_full_history=True, **selection)
                self.assertTrue(fifo["full_history_verified"])
                self.assertEqual([(row["payment_id"], row["attributed_revenue_rub"]) for row in fifo["allocations"]],
                                 [(legacy_id, Decimal("25.00")), ("tb-" + topup, Decimal("125.01"))])
                fee = dict(
                    fee_id="tbank-fee-1", payment_id="tb-" + topup, charge_ref="tbank-mixed-charge",
                    model="Seedance", source_ref="test-model-fees", amount_rub="5.00",
                )
                model = read_selected_model_profitability(
                    c, c, **selection, expected_payment_fee_ids=["tbank-fee-1"], payment_fee_entries=[fee],
                )["models"][0]
                self.assertEqual(model["revenue_rub"], Decimal("150.01"))
                self.assertEqual(model["payment_fees_rub"], Decimal("5.00"))
                self.assertIsNone(model["contribution_rub"])
                period_start = datetime.fromisoformat("2026-06-04T13:30:00+03:00")
                period_end = datetime.fromisoformat("2026-06-04T14:01:00+03:00")
                period_report = read_selected_model_profitability(
                    c, c, **selection, reporting_start_at=period_start, reporting_end_at=period_end,
                    expected_payment_fee_ids=["tbank-fee-1"], payment_fee_entries=[fee],
                )
                self.assertEqual(period_report["models"][0]["revenue_rub"], Decimal("150.01"))
                self.assertEqual(period_report["models"][0]["payment_fees_rub"], Decimal("5.00"))
                self.assertEqual(period_report["period_start"], period_start.isoformat())
                exact_debit_time = datetime.fromisoformat("2026-06-04T14:00:00+03:00")
                closed_report = read_selected_model_profitability(
                    c, c, **selection, reporting_start_at=period_start, reporting_end_at=exact_debit_time,
                )
                self.assertEqual(closed_report["models"], [])
            self.assertIsNone(result["receipts"])
            self.assertIsNone(result["cash_refunds"])
            self.assertIsNone(result["payment_fees"])
            self.assertIsNone(result["net_receipts"])
            self.assertEqual(result["recorded_cash_by_processor"]["tbank"]["receipts"], Decimal("375.00"))
            self.assertIsNone(result["cash_surplus_after_tax"])
            with self.assertRaisesRegex(ValueError, "duplicate T-Bank order ID"):
                reconcile_tbank_receipts(c, order_ids=[topup, "tb-" + topup])
            with self.assertRaisesRegex(ValueError, "requires an applied order"):
                reconcile_tbank_receipts(c, order_ids=[pending])

            c.execute("UPDATE public.bot_balance_ledger SET delta_tokens = 11 WHERE id = 194001")
            c.commit()
            with self.assertRaisesRegex(ValueError, "token credit evidence disagree"):
                reconcile_tbank_receipts(c, order_ids=[topup])

            c.execute("UPDATE public.bot_balance_ledger SET delta_tokens = 10 WHERE id = 194001")
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT 194003, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id
                  FROM public.bot_balance_ledger WHERE id = 194001
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "ambiguous token credits"):
                reconcile_tbank_receipts(c, order_ids=[topup])
            self.assertEqual(query("tbank_receipts", "2026-06-04", "2026-06-05", connect=self.reader), [{
                "day_msk": datetime(2026, 6, 4).date(), "payment_count": 1,
                "gross_receipts_rub": Decimal("249.99"), "distinct_customers": 1,
            }])

    def test_yookassa_attribution_isolated_by_billing_user(self):
        payment_id = "fifo-payment"
        ref_id = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))
        generations = [
            {"status": "success", "charge_ref": "fifo-other", "charge_reason": "kling_hold", "model": "Kling"},
            {"status": "success", "charge_ref": "fifo-owner", "charge_reason": "seedance25_video", "model": "Seedance"},
        ]
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 101, 10, 50.00, 'applied', 'succeeded', 'topup')
                """, (payment_id,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (9101, '2026-02-01 12:00Z', 10, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 101),
                    (9102, '2026-02-01 12:01Z', -7, 'kling_hold', '{}', 'fifo-other', 202),
                    (9103, '2026-02-01 12:02Z', -6, 'seedance25_video', '{}', 'fifo-owner', 101)
                """, (payment_id, ref_id))
            c.commit()

            result = reconcile_yookassa_token_revenue(
                c, payment_ids=[payment_id], generation_entries=generations,
            )
            self.assertEqual(result["allocations"], [{
                "charge_id": "fifo-owner", "payment_id": payment_id, "model": "Seedance",
                "tokens": 6, "attributed_revenue_rub": Decimal("30.00"),
            }])
            self.assertEqual(result["unattributed_tokens"], 7)
            self.assertEqual(result["unconsumed_paid_tokens"], 4)

            c.execute("UPDATE public.bot_balance_ledger SET telegram_user_id = 202 WHERE id = 9101")
            c.commit()
            with self.assertRaisesRegex(ValueError, "credit evidence disagree"):
                reconcile_yookassa_token_revenue(c, payment_ids=[payment_id], generation_entries=generations)
            c.execute("UPDATE public.bot_balance_ledger SET telegram_user_id = 101 WHERE id = 9101")
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT 9104, created_at, delta_tokens, reason, meta, NULL, telegram_user_id
                  FROM public.bot_balance_ledger WHERE id = 9101
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "credit is ambiguous"):
                reconcile_yookassa_token_revenue(c, payment_ids=[payment_id], generation_entries=generations)

    def test_yookassa_fifo_withholds_revenue_for_cash_refunded_topups(self):
        payment_id = "fifo-cash-refund-payment"
        payment_ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))
        generation = dict(status="success", charge_ref="fifo-cash-refund-charge",
                          charge_reason="seedance25_video", model="Seedance")
        with self.connect() as c:
            c.execute("INSERT INTO public.bot_user_balance VALUES (19301, 5)")
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 19301, 10, 50.00, 'applied', 'succeeded', 'topup')
                """, (payment_id,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (193001, '2026-06-03 10:00Z', 10, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 19301),
                    (193002, '2026-06-03 10:01Z', -5, 'seedance25_video',
                     '{}', 'fifo-cash-refund-charge', 19301)
                """, (payment_id, payment_ref))
            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount,
                     currency, provider_created_at)
                VALUES ('fifo-cash-refund', %s, 'new', 'test-fifo-shop', 'pending', 20.00, 50.00,
                        'RUB', '2026-06-03 10:02Z')
                """, (payment_id,))
            c.commit()
            args = dict(payment_ids=[payment_id], generation_entries=[generation])
            for status in ("pending", "canceled"):
                with self.subTest(status=status):
                    c.execute("UPDATE public.yookassa_refunds SET status = %s WHERE refund_id = 'fifo-cash-refund'",
                              (status,))
                    c.commit()
                    result = reconcile_yookassa_token_revenue(c, **args, replay_full_history=True)
                    self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("25"))

            c.execute("UPDATE public.yookassa_refunds SET status = 'succeeded' WHERE refund_id = 'fifo-cash-refund'")
            c.commit()
            for replay_full_history in (False, True):
                with self.subTest(replay_full_history=replay_full_history):
                    with self.assertRaisesRegex(ValueError, "recorded cash refund"):
                        reconcile_yookassa_token_revenue(c, **args, replay_full_history=replay_full_history)

    def test_yookassa_fifo_distinguishes_linked_account_from_shared_ledger(self):
        payment_id = "linked-owner-fifo-payment"
        payment_ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))
        generation = {
            "status": "success", "charge_ref": "linked-owner-charge",
            "charge_reason": "seedance25_video", "model": "Seedance",
        }
        with self.connect() as c:
            c.execute(
                "INSERT INTO public.workspace_accounts (id, telegram_user_id) VALUES (501, 9501)"
            )
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 501, 10, 50.00, 'applied', 'succeeded', 'topup')
                """, (payment_id,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (95001, '2026-06-01 10:00Z', 10, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 501),
                    (95002, '2026-06-01 10:01Z', -5, 'seedance25_video',
                     '{}', 'linked-owner-charge', 9501)
                """, (payment_id, payment_ref))
            c.commit()

            with self.assertRaisesRegex(ValueError, "verified canonical FIFO replay"):
                reconcile_yookassa_token_revenue(
                    c, payment_ids=[payment_id], generation_entries=[generation],
                )

            c.execute("UPDATE public.bot_balance_ledger SET telegram_user_id = 501 WHERE id = 95002")
            c.execute("UPDATE public.yookassa_payment_intents SET user_id = 9501 WHERE payment_id = %s", (payment_id,))
            c.commit()

            result = reconcile_yookassa_token_revenue(
                c, payment_ids=[payment_id], generation_entries=[generation],
            )
            self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("25.00"))

            c.execute(
                "INSERT INTO public.workspace_accounts (id, telegram_user_id) VALUES (502, 9501)"
            )
            c.commit()
            with self.assertRaisesRegex(ValueError, "multiple workspace accounts"):
                reconcile_yookassa_token_revenue(
                    c, payment_ids=[payment_id], generation_entries=[generation],
                )

    def test_yookassa_fifo_blocks_linked_alias_history_until_canonical_replay(self):
        payment_id = "canonical-alias-history-payment"
        payment_ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))
        generation = dict(status="success", charge_ref="canonical-alias-charge",
                          charge_reason="seedance25_video", model="Seedance")
        with self.connect() as c:
            c.execute("INSERT INTO public.workspace_accounts VALUES (19101, 29101)")
            c.execute("INSERT INTO public.bot_user_balance VALUES (19101, 5), (29101, 0)")
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 19101, 10, 50.00, 'applied', 'succeeded', 'topup')
                """, (payment_id,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (191001, '2026-06-02 10:00Z', 10, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 19101),
                    (191002, '2026-06-02 10:01Z', -5, 'seedance25_video',
                     '{}', 'canonical-alias-charge', 19101)
                """, (payment_id, payment_ref))
            c.commit()
            args = dict(payment_ids=[payment_id], generation_entries=[generation], replay_full_history=True)
            result = reconcile_yookassa_token_revenue(c, **args)
            self.assertTrue(result["full_history_verified"])
            self.assertEqual(result["models"][0]["attributed_revenue_rub"], Decimal("25"))

            c.execute("INSERT INTO public.workspace_accounts VALUES (19102, 29101)")
            c.commit()
            with self.assertRaisesRegex(ValueError, "complete alias-ledger verification"):
                reconcile_yookassa_token_revenue(c, **args)

            c.execute("DELETE FROM public.workspace_accounts WHERE id = 19102")
            c.execute("UPDATE public.bot_user_balance SET balance_tokens = 1 WHERE telegram_user_id = 29101")
            c.commit()
            with self.assertRaisesRegex(ValueError, "complete alias-ledger verification"):
                reconcile_yookassa_token_revenue(c, **args)

            c.execute("UPDATE public.bot_user_balance SET balance_tokens = 0 WHERE telegram_user_id = 29101")
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (191003, '2026-06-02 09:00Z', 2, 'welcome_bonus', '{}', 'alias-bonus', 29101),
                    (191004, '2026-06-02 10:02Z', -2, 'seedance25_video', '{}', 'alias-debit', 29101)
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "canonical FIFO replay"):
                reconcile_yookassa_token_revenue(c, **args)

            alias_generation = dict(generation, charge_ref="alias-debit", model="Legacy Seedance")
            bonus = {
                "ledger_id": "191003", "user_id": 29101, "tokens": 2, "reason": "welcome_bonus",
                "credited_at": datetime(2026, 6, 2, 9, tzinfo=timezone.utc),
            }
            args.update(generation_entries=[generation, alias_generation], verified_bonus_credits=[bonus])
            with self.assertRaisesRegex(ValueError, "canonical FIFO replay"):
                reconcile_yookassa_token_revenue(c, **args)

            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (191005, '2026-06-02 09:30Z', -2, 'account_balance_merge', '{}', 'alias-transfer', 29101),
                    (191006, '2026-06-02 09:30Z', 2, 'account_balance_merge', '{}', 'alias-transfer', 19101)
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "canonical FIFO replay"):
                reconcile_yookassa_token_revenue(c, **args)

    def test_yookassa_attribution_detects_generation_refunds_by_ref_and_original_tag(self):
        kling = {
            "status": "success", "charge_ref": "rollback-kling",
            "charge_reason": "kling_hold", "model": "Kling",
        }
        suno = {
            "status": "success", "charge_ref": "rollback-suno-debit",
            "charge_reason": "suno_generation", "model": "Suno",
        }
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (9201, '2026-03-01 12:00Z', -3, 'kling_hold', '{}', 'rollback-kling', 303),
                    (9202, '2026-03-01 12:01Z', 3, 'kling_rollback', '{}', 'rollback-kling', 303),
                    (9203, '2026-03-01 12:02Z', -2, 'suno_generation',
                     '{"ref_tag":"original-suno-job"}', 'rollback-suno-debit', 303),
                    (9204, '2026-03-01 12:03Z', 2, 'suno_refund',
                     '{"ref_tag":"unrelated-suno-job"}', 'unrelated-suno-refund', 303)
                """)
            c.commit()
            result = reconcile_yookassa_token_revenue(c, payment_ids=[], generation_entries=[suno])
            self.assertEqual(result["unattributed_tokens"], 2)

            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES (9205, '2026-03-01 12:04Z', 2, 'suno_refund',
                        '{"ref_tag":"original-suno-job"}', 'rollback-suno-credit', 303)
                """)
            c.commit()

            for generation in (kling, suno):
                with self.subTest(model=generation["model"]):
                    with self.assertRaisesRegex(ValueError, "linked token refund evidence"):
                        reconcile_yookassa_token_revenue(c, payment_ids=[], generation_entries=[generation])

    def test_yookassa_replays_refunds_only_with_complete_balance_history(self):
        payments = ["history-old", "history-new"]
        references = [str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment}")) for payment in payments]
        generations = [
            dict(status="failed", charge_ref="history-hold", charge_reason="kling_hold", model="Kling"),
            dict(status="success", charge_ref="history-during", charge_reason="workspace_music", model="Suno"),
            dict(status="success", charge_ref="history-after", charge_reason="seedance25_video", model="Seedance"),
        ]
        with self.connect() as c:
            c.execute("INSERT INTO public.bot_user_balance VALUES (404, 6)")
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 404, 6, 12.00, 'applied', 'succeeded', 'topup'),
                    (%s, 404, 10, 50.00, 'applied', 'succeeded', 'topup')
                """, payments)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (9301, '2026-04-01 12:00Z', 6, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 404),
                    (9302, '2026-04-01 12:01Z', 10, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 404),
                    (9303, '2026-04-01 12:02Z', -8, 'kling_hold', '{}', 'history-hold', 404),
                    (9304, '2026-04-01 12:03Z', -3, 'workspace_music', '{}', 'history-during', 404),
                    (9305, '2026-04-01 12:04Z', 8, 'kling_rollback', '{}', 'history-hold', 404),
                    (9306, '2026-04-01 12:05Z', -7, 'seedance25_video', '{}', 'history-after', 404)
                """, (payments[0], references[0], payments[1], references[1]))
            c.commit()

            result = reconcile_yookassa_token_revenue(c, payment_ids=payments,
                                                      generation_entries=generations, replay_full_history=True)
            amounts = {row["model"]: row["attributed_revenue_rub"] for row in result["models"]}
            self.assertEqual(amounts, {"Suno": Decimal("15"), "Seedance": Decimal("17")})
            self.assertEqual(result["unconsumed_paid_tokens"], 6)

            with self.assertRaisesRegex(ValueError, "missing or unclassified ledger entries"):
                reconcile_yookassa_token_revenue(c, payment_ids=payments,
                                                 generation_entries=generations[:2], replay_full_history=True)

            c.execute("UPDATE public.bot_user_balance SET balance_tokens = 7 WHERE telegram_user_id = 404")
            c.commit()
            with self.assertRaisesRegex(ValueError, "does not match the recorded balance"):
                reconcile_yookassa_token_revenue(c, payment_ids=payments,
                                                 generation_entries=generations, replay_full_history=True)

    def test_yookassa_replays_verified_bonus_credits_without_recognizing_revenue(self):
        payment_id = "bonus-history-payment"
        payment_ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))
        bonus = dict(ledger_id="9401", user_id=505, tokens=3, reason="fixture_welcome_grant",
                     credited_at=datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc))
        generations = [
            dict(status="failed", charge_ref="bonus-hold", charge_reason="kling_hold", model="Kling"),
            dict(status="success", charge_ref="bonus-during", charge_reason="workspace_music", model="Suno"),
            dict(status="success", charge_ref="bonus-after", charge_reason="seedance25_video", model="Seedance"),
        ]
        with self.connect() as c:
            c.execute("INSERT INTO public.bot_user_balance VALUES (505, 2)")
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 505, 5, 20.00, 'applied', 'succeeded', 'topup')
                """, (payment_id,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (9401, '2026-05-01 12:00Z', 3, 'fixture_welcome_grant', '{}', NULL, 505),
                    (9402, '2026-05-01 12:01Z', 5, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 505),
                    (9403, '2026-05-01 12:02Z', -4, 'kling_hold', '{}', 'bonus-hold', 505),
                    (9404, '2026-05-01 12:03Z', -2, 'workspace_music', '{}', 'bonus-during', 505),
                    (9405, '2026-05-01 12:04Z', 4, 'kling_rollback', '{}', 'bonus-hold', 505),
                    (9406, '2026-05-01 12:05Z', -4, 'seedance25_video', '{}', 'bonus-after', 505)
                """, (payment_id, payment_ref))
            c.commit()
            inputs = dict(payment_ids=[payment_id], generation_entries=generations, replay_full_history=True)
            result = reconcile_yookassa_token_revenue(c, **inputs, verified_bonus_credits=[bonus])
            models = {row["model"]: row for row in result["models"]}
            self.assertEqual(models["Suno"]["attributed_revenue_rub"], Decimal("8"))
            self.assertEqual(models["Seedance"]["attributed_revenue_rub"], Decimal("4"))
            self.assertEqual(models["Seedance"]["attributed_tokens"], 1)
            self.assertEqual(models["Seedance"]["bonus_tokens"], 3)
            self.assertEqual(result["bonus_tokens_used"], 3)
            self.assertEqual(result["unconsumed_paid_tokens"], 2)

            with self.assertRaisesRegex(ValueError, "missing or unclassified ledger entries"):
                reconcile_yookassa_token_revenue(c, **inputs)
            with self.assertRaisesRegex(ValueError, "does not match the balance ledger"):
                reconcile_yookassa_token_revenue(c, **inputs, verified_bonus_credits=[{**bonus, "tokens": 2}])
            with self.assertRaisesRegex(ValueError, "verified non-sale grant reason"):
                reconcile_yookassa_token_revenue(c, **inputs, verified_bonus_credits=[
                    {**bonus, "ledger_id": "9402", "reason": "yookassa_topup"},
                ])
            c.execute("""
                UPDATE public.bot_balance_ledger SET meta = '{"payment_id":"unexpected-sale"}'
                 WHERE id = 9401
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "does not match the balance ledger"):
                reconcile_yookassa_token_revenue(c, **inputs, verified_bonus_credits=[bonus])

    def test_yookassa_cash_refunds_match_payment_shop_and_independent_statement(self):
        payments = ["cash-old", "cash-new"]
        refund_ids = [("old-shop", "refund-shared"), ("new-shop", "refund-shared")]
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    ('cash-old', 606, 10, 100.00, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"legacy","yookassa_shop_id":"old-shop"}'),
                    ('cash-new', 607, 15, 150.00, 'applied', 'succeeded', 'subscription',
                     '{"yookassa_account":"new","yookassa_shop_id":"new-shop"}'),
                    ('cash-no-refund', 608, 4, 20.00, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"new","yookassa_shop_id":"new-shop"}')
                """)
            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount,
                     currency, provider_created_at)
                VALUES
                    ('refund-shared', 'cash-old', 'legacy', 'old-shop', 'succeeded', 25, 100, 'RUB', '2026-07-01 12:00Z'),
                    ('refund-shared', 'cash-new', 'new', 'new-shop', 'succeeded', 50, 150, 'RUB', '2026-07-01 12:00Z'),
                    ('refund-pending', 'cash-new', 'new', 'new-shop', 'pending', 10, 150, 'RUB', '2026-07-01 12:00Z')
                """)
            c.commit()

            observed = reconcile_yookassa_cash(c, payment_ids=payments)
            self.assertEqual(observed["recorded_cash_refunds_rub"], Decimal("75.00"))
            self.assertIsNone(observed["net_receipts_rub"])
            self.assertIsNone(observed["cash_refunds_rub"])

            reconciled = reconcile_yookassa_cash(c, payment_ids=payments, expected_refunds=refund_ids)
            self.assertEqual(reconciled["gross_receipts_rub"], Decimal("250.00"))
            self.assertIsNone(reconciled["cash_refunds_rub"])
            self.assertIsNone(reconciled["net_receipts_rub"])
            self.assertEqual(reconciled["recorded_cash_refunds_rub"], Decimal("75.00"))
            self.assertFalse(reconciled["refund_scope_authenticity_verified"])
            self.assertEqual(reconciled["succeeded_refund_count"], 2)
            self.assertEqual([row["net_receipts_rub"] for row in reconciled["shops"]], [None, None])
            no_refund = reconcile_yookassa_cash(c, payment_ids=["cash-no-refund"], expected_refunds=[])
            self.assertIsNone(no_refund["net_receipts_rub"])
            self.assertEqual(no_refund["recorded_cash_refunds_rub"], Decimal("0.00"))

            with self.assertRaisesRegex(ValueError, "do not match supplied expected refund IDs"):
                reconcile_yookassa_cash(c, payment_ids=payments, expected_refunds=refund_ids[:1])

            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount,
                     currency, provider_created_at)
                VALUES ('extra-cash-refund', 'cash-old', 'legacy', 'old-shop', 'succeeded',
                        80, 100, 'RUB', '2026-07-02 12:00Z')
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "exceed the original payment amount"):
                reconcile_yookassa_cash(c, payment_ids=payments)

            c.execute("""
                UPDATE public.yookassa_refunds SET shop_account = 'new', shop_id = 'new-shop', amount = 10
                 WHERE refund_id = 'extra-cash-refund'
                """)
            c.commit()
            with self.assertRaisesRegex(ValueError, "disagrees with the original payment shop"):
                reconcile_yookassa_cash(c, payment_ids=payments)

    def test_yookassa_cash_reconciles_imported_fees_and_keeps_incomplete_totals_unknown(self):
        from analytics.financial_import_pipeline import import_payment_fee_csv_to_staging

        payments = ["fee-cash-old", "fee-cash-new"]
        fee_ids = ["settlement-fee-old", "settlement-fee-new"]
        header = (
            "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document,"
            "rate_to_rub,rate_date,rate_source\n"
        )
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    ('fee-cash-old', 701, 10, 100, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"legacy","yookassa_shop_id":"fee-old-shop"}'),
                    ('fee-cash-new', 702, 15, 150, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"new","yookassa_shop_id":"fee-new-shop"}'),
                    ('fee-wrong-shop', 703, 4, 20, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"new","yookassa_shop_id":"fee-new-shop"}')
                """)
            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount, currency)
                VALUES ('fee-cash-refund', 'fee-cash-old', 'legacy', 'fee-old-shop', 'succeeded', 25, 100, 'RUB')
                """)
            import_payment_fee_csv_to_staging(c, source_document="fee-statement", content=header + (
                "settlement-fee-old,fee-cash-old,legacy,3,RUB,2026-08-01,fee-statement,1,2026-08-01,statement\n"
                "settlement-fee-new,fee-cash-new,new,5,RUB,2026-08-01,fee-statement,1,2026-08-01,statement\n"
                "wrong-shop-fee,fee-wrong-shop,legacy,1,RUB,2026-08-01,fee-statement,1,2026-08-01,statement\n"
            ))
            c.commit()
            inputs = dict(payment_ids=payments, expected_refunds=[("fee-old-shop", "fee-cash-refund")],
                          fee_connection=c)
            observed = reconcile_yookassa_cash(c, **inputs)
            self.assertEqual(observed["recorded_payment_fees_rub"], Decimal("8.00"))
            self.assertIsNone(observed["net_after_payment_fees_rub"])

            result = reconcile_yookassa_cash(c, **inputs, expected_fee_ids=fee_ids)
            self.assertIsNone(result["payment_fees_rub"])
            self.assertIsNone(result["net_after_payment_fees_rub"])
            self.assertEqual(result["recorded_payment_fees_rub"], Decimal("8.00"))
            self.assertTrue(result["refund_ids_match"])
            self.assertFalse(result["refund_scope_authenticity_verified"])
            with self.assertRaisesRegex(ValueError, "do not match independently verified fee IDs"):
                reconcile_yookassa_cash(c, **inputs, expected_fee_ids=fee_ids[:1])
            with self.assertRaisesRegex(ValueError, "disagree with their originating payment"):
                reconcile_yookassa_cash(c, payment_ids=["fee-wrong-shop"], fee_connection=c)

            import_payment_fee_csv_to_staging(c, source_document="pending-fee-statement", content=header + (
                "pending-fee,fee-cash-old,legacy,2,RUB,2026-08-01,pending-fee-statement,,,\n"
            ))
            c.commit()
            incomplete = reconcile_yookassa_cash(c, **inputs, expected_fee_ids=[*fee_ids, "pending-fee"])
            self.assertIsNone(incomplete["payment_fees_rub"])
            self.assertIsNone(incomplete["net_after_payment_fees_rub"])
            self.assertIsNone(incomplete["shops"][1]["payment_fees_rub"])
            self.assertEqual(incomplete["shops"][1]["recorded_payment_fees_rub"], Decimal("5.00"))

            import_payment_fee_csv_to_staging(c, source_document="duplicate-fee-statement", content=header + (
                "settlement-fee-old,fee-cash-old,legacy,3,RUB,2026-08-01,duplicate-fee-statement,1,2026-08-01,statement\n"
            ))
            c.commit()
            with self.assertRaisesRegex(ValueError, "Duplicate payment fee fee_id"):
                reconcile_yookassa_cash(c, **inputs)

    def test_cash_statement_requires_fee_evidence_for_every_payment(self):
        from analytics.financial_import_pipeline import import_payment_fee_csv_to_staging

        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    ('coverage-fee-old', 19001, 10, 100, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"legacy","yookassa_shop_id":"coverage-old-shop"}'),
                    ('coverage-fee-new', 19002, 10, 100, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"new","yookassa_shop_id":"coverage-new-shop"}')
            """)
            header = ("fee_id,payment_id,shop_account,amount,currency,charged_at,source_document,"
                      "rate_to_rub,rate_date,rate_source\n")
            import_payment_fee_csv_to_staging(c, source_document="coverage-fee-first", content=header + (
                "coverage-fee-1,coverage-fee-old,legacy,3,RUB,2026-10-01,coverage-fee-first,1,2026-10-01,fixture\n"
            ))
            c.commit()
            args = dict(payment_ids=["coverage-fee-old", "coverage-fee-new"],
                        expected_refunds=[], fee_connection=c)
            result = reconcile_yookassa_cash(c, **args, expected_fee_ids=["coverage-fee-1"])
            self.assertEqual(result["missing_fee_payment_count"], 1)
            self.assertIsNone(result["payment_fees_rub"])
            self.assertIsNone(result["net_after_payment_fees_rub"])
            self.assertFalse(result["fees_verified"])
            shops = {row["shop_account"]: row for row in result["shops"]}
            self.assertIsNone(shops["legacy"]["payment_fees_rub"])
            self.assertEqual(shops["legacy"]["recorded_payment_fees_rub"], Decimal("3"))
            self.assertIsNone(shops["new"]["payment_fees_rub"])

            import_payment_fee_csv_to_staging(c, source_document="coverage-fee-zero", content=header + (
                "coverage-fee-2,coverage-fee-new,new,0,RUB,2026-10-01,coverage-fee-zero,1,2026-10-01,fixture\n"
            ))
            c.commit()
            result = reconcile_yookassa_cash(c, **args,
                                             expected_fee_ids=["coverage-fee-1", "coverage-fee-2"])
            self.assertFalse(result["fees_verified"])
            self.assertEqual(result["missing_fee_payment_count"], 0)
            self.assertIsNone(result["payment_fees_rub"])
            self.assertIsNone(result["net_after_payment_fees_rub"])
            self.assertEqual(result["recorded_payment_fees_rub"], Decimal("3"))

    def test_imported_provider_cost_requires_invoice_terminal_status_and_unique_original_debit(self):
        from analytics.financial_import_pipeline import import_provider_cost_csv_to_staging

        header = (
            "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document,"
            "rate_to_rub,rate_date,rate_source\n"
        )
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES
                    ('kie', 'Seedance 2.5', 'invoice-task', 'invoice-job',
                     'invoice-charge', 'seedance25_video', '2026-09-01 12:00Z'),
                    ('other', 'Seedance 2.5', 'invoice-task', 'other-invoice-job',
                     'other-invoice-charge', 'seedance25_video', '2026-09-01 12:00Z')
                """)
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES
                    ('kie', 'invoice-task', 'running', '2026-09-01 12:01Z', 'fixture'),
                    ('kie', 'invoice-task', 'success', '2026-09-01 12:02Z', 'fixture'),
                    ('other', 'invoice-task', 'failed', '2026-09-01 12:03Z', 'fixture')
                """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES
                    (9501, '2026-09-01 12:00Z', -10, 'seedance25_video', '{}', 'invoice-charge'),
                    (9502, '2026-09-01 12:03Z', 10, 'seedance25_video_refund', '{}', 'invoice-charge')
                """)
            import_provider_cost_csv_to_staging(c, source_document="kie-test-invoice", content=header + (
                "kie-invoice-cost,kie,Seedance 2.5,invoice-task,2,USD,2026-09-01,"
                "kie-test-invoice,90,2026-09-01,fixture-rate\n"
            ))
            c.commit()
            selection = dict(provider="kie", source_documents=["kie-test-invoice"])
            observed = reconcile_imported_provider_costs(c, c, **selection)
            self.assertEqual(observed["matched_count"], 1)
            self.assertIsNone(observed["total_rub"])
            with self.assertRaisesRegex(ValueError, "At least one independently verified invoice entry ID is required"):
                reconcile_imported_provider_costs(c, c, **selection, expected_entry_ids=[])

            confirmed = dict(**selection, expected_entry_ids=["kie-invoice-cost"], coverage_manifest=[{
                    "source_document": "kie-test-invoice", "control_entry_count": 1,
                    "control_totals_by_currency": {"USD": "2"},
                    "manifest_source": "provider export index", "manifest_reference": "kie-2026-09",
                }],
                period_start="2026-09-01", period_end="2026-09-02")
            result = reconcile_imported_provider_costs(c, c, **confirmed)
            self.assertFalse(result["is_reconciled"])
            self.assertFalse(result["invoice_verified"])
            self.assertFalse(result["source_coverage_verified"])
            self.assertFalse(result["source_coverage_authenticity_verified"])
            self.assertIsNone(result["total_rub"])

            import_provider_cost_csv_to_staging(c, source_document="kie-test-invoice-pending", content=header + (
                "kie-invoice-pending,kie,Seedance 2.5,invoice-task,1,USD,2026-09-01,"
                "kie-test-invoice-pending,,,\n"
            ))
            c.commit()
            pending = reconcile_imported_provider_costs(
                c, c, provider="kie", source_documents=["kie-test-invoice", "kie-test-invoice-pending"],
                expected_entry_ids=["kie-invoice-cost", "kie-invoice-pending"],
                coverage_manifest=[{
                    "source_document": "kie-test-invoice", "control_entry_count": 1,
                    "control_totals_by_currency": {"USD": "2"},
                    "manifest_source": "provider export index", "manifest_reference": "kie-2026-09",
                }, {
                    "source_document": "kie-test-invoice-pending", "control_entry_count": 1,
                    "control_totals_by_currency": {"USD": "1"},
                    "manifest_source": "provider export index", "manifest_reference": "kie-2026-09",
                }],
                period_start="2026-09-01", period_end="2026-09-02",
            )
            self.assertEqual(pending["matched_count"], 2)
            self.assertEqual(
                pending["ambiguous_generation_refs"], ["invoice-task"]
            )
            self.assertEqual(
                {issue["reason"] for issue in pending["issues"]},
                {"multiple_invoice_lines_for_generation"},
            )
            self.assertIsNone(pending["total_rub"])
            self.assertIsNone(pending["by_model"][0]["total_rub"])

            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (9503, '2026-09-01 12:01Z', -1, 'seedance25_video', '{}', 'invoice-charge')
                """)
            c.commit()
            ambiguous = reconcile_imported_provider_costs(c, c, **confirmed)
            self.assertIsNone(ambiguous["total_rub"])
            self.assertEqual(ambiguous["issues"][0]["reason"], "charge_ambiguous")

            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES ('kie', 'invoice-task', 'failed', '2026-09-01 12:02Z', 'fixture')
                """)
            c.commit()
            conflict = reconcile_imported_provider_costs(c, c, **confirmed)
            self.assertIsNone(conflict["total_rub"])
            self.assertEqual(conflict["issues"][0]["reason"], "generation_not_successful")

    def test_model_profitability_reader_combines_postgres_sources_without_certifying_scope(self):
        from analytics.financial_import_pipeline import import_provider_cost_csv_to_staging
        from analytics.model_profitability_reader import read_selected_model_profitability

        payment = "model-reader-payment"
        ref = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment}"))
        with self.connect() as c:
            c.execute("INSERT INTO public.bot_user_balance VALUES (19201, 50)")
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    (%s, 19201, 100, 1000, 'applied', 'succeeded', 'topup')
                """, (payment,))
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (192001, '2026-11-01 12:00Z', 100, 'yookassa_topup',
                     jsonb_build_object('payment_id', %s::text), %s, 19201),
                    (192002, '2026-11-01 12:01Z', -50, 'seedance25_video',
                     '{}', 'model-reader-charge', 19201)
                """, (payment, ref))
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES ('kie', 'Seedance 2.5', 'model-reader-task', 'model-reader-job',
                        'model-reader-charge', 'seedance25_video', '2026-11-01 12:01Z');
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES ('kie', 'model-reader-task', 'success', '2026-11-01 12:02Z', 'fixture')
                """)
            import_provider_cost_csv_to_staging(c, source_document="model-reader-invoice", content=(
                "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document,"
                "rate_to_rub,rate_date,rate_source\n"
                "model-reader-cost,kie,Seedance 2.5,model-reader-task,100,RUB,2026-11-01,"
                "model-reader-invoice,1,2026-11-01,fixture\n"
            ))
            c.commit()
            result = read_selected_model_profitability(
                c, c, payment_ids=[payment], generation_entries=[
                    dict(status="success", charge_ref="model-reader-charge",
                         charge_reason="seedance25_video", model="Seedance 2.5"),
                ], provider_invoices={"kie": dict(source_documents=["model-reader-invoice"],
                                                  expected_entry_ids=["model-reader-cost"],
                                                  coverage_manifest=[{
                                                      "source_document": "model-reader-invoice",
                                                      "control_entry_count": 1,
                                                      "control_totals_by_currency": {"RUB": "100"},
                                                      "manifest_source": "provider export index",
                                                      "manifest_reference": "model-reader-2026-11",
                                                  }],
                                                  )},
                reporting_start_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
                reporting_end_at=datetime(2026, 11, 2, tzinfo=timezone.utc),
            )
            row = result["models"][0]
            self.assertEqual(row["revenue_rub"], Decimal("500"))
            self.assertIsNone(row["provider_cost_rub"])
            self.assertIsNone(row["contribution_rub"])
            self.assertFalse(row["is_complete"])
            self.assertIn("verified_reporting_scope", row["missing_evidence"])
            self.assertIn("model_payment_fee_attribution", row["missing_evidence"])

    def test_cash_statement_finalizes_only_when_scope_and_all_outflows_are_verified(self):
        from analytics.financial_import_pipeline import (
            import_payment_fee_csv_to_staging, import_provider_cost_csv_to_staging,
        )

        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    ('statement-payment', 801, 10, 100, 'applied', 'succeeded', 'topup',
                     '{"yookassa_account":"legacy","yookassa_shop_id":"statement-shop"}');
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount, currency)
                VALUES ('statement-refund', 'statement-payment', 'legacy', 'statement-shop', 'succeeded', 10, 100, 'RUB');
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES ('kie', 'Seedance 2.5', 'statement-task', 'statement-job',
                        'statement-charge', 'seedance25_video', '2026-10-01 12:00Z');
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES ('kie', 'statement-task', 'success', '2026-10-01 12:01Z', 'fixture');
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (9601, '2026-10-01 12:00Z', -10, 'seedance25_video', '{}', 'statement-charge');
                """)
            import_payment_fee_csv_to_staging(c, source_document="statement-fees", content=(
                "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document,"
                "rate_to_rub,rate_date,rate_source\n"
                "statement-fee,statement-payment,legacy,3,RUB,2026-10-01,statement-fees,1,2026-10-01,fixture\n"
            ))
            import_provider_cost_csv_to_staging(c, source_document="statement-costs", content=(
                "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document,"
                "rate_to_rub,rate_date,rate_source\n"
                "statement-cost,kie,Seedance 2.5,statement-task,18,RUB,2026-10-01,"
                "statement-costs,1,2026-10-01,fixture\n"
            ))
            c.commit()
            inputs = dict(
                payment_ids=["statement-payment"], expected_refunds=[("statement-shop", "statement-refund")],
                expected_fee_ids=["statement-fee"], provider_invoices={
                    "kie": dict(source_documents=["statement-costs"], expected_entry_ids=["statement-cost"],
                        coverage_manifest=[{
                            "source_document": "statement-costs", "control_entry_count": 1,
                            "control_totals_by_currency": {"RUB": "18"},
                            "manifest_source": "provider export index",
                            "manifest_reference": "statement-2026-10",
                        }],
                        period_start="2026-10-01", period_end="2026-10-02"),
                },
                operating_expense_entries=[dict(source_document="fixtures-bank", entry_id="expense", amount_rub="2")],
                tax_entries=[dict(source_document="fixtures-bank", entry_id="tax", amount_rub="7")],
                verified_scope_ref="verified-test-scope",
            )
            result = reconcile_selected_cash_statement(c, c, **inputs)
            self.assertIsNone(result["net_receipts"])
            self.assertIsNone(result["payment_fees"])
            self.assertEqual(result["recorded_cash_by_processor"]["yookassa"]["receipts"], Decimal("100.00"))
            self.assertEqual(result["recorded_cash_by_processor"]["yookassa"]["cash_refunds"], Decimal("10.00"))
            self.assertEqual(result["recorded_cash_by_processor"]["yookassa"]["payment_fees"], Decimal("3.00"))
            self.assertEqual(result["provider_costs_by_provider"], {"kie": None})
            self.assertIsNone(result["cash_surplus_after_tax"])
            self.assertIsNone(result["cash_margin_pct"])

            for override, missing in (
                ({"tax_entries": None}, "taxes"),
                ({"operating_expense_entries": None}, "operating_expenses"),
                ({"expected_fee_ids": None}, "payment_fees"),
                ({"provider_invoices": None}, "provider_costs"),
            ):
                with self.subTest(missing=missing):
                    incomplete = reconcile_selected_cash_statement(c, c, **{**inputs, **override})
                    self.assertIn(missing, incomplete["missing"])
                    self.assertIsNone(incomplete["cash_surplus_after_tax"])
            unverified = reconcile_selected_cash_statement(c, c, **{**inputs, "verified_scope_ref": None})
            self.assertIsNone(unverified["net_receipts"])
            self.assertIsNone(unverified["cash_surplus_after_tax"])
            self.assertIsNone(unverified["cash_margin_pct"])
            with self.assertRaisesRegex(ValueError, "Duplicate verified expense or tax entry"):
                reconcile_selected_cash_statement(c, c, **{**inputs, "tax_entries": inputs["operating_expense_entries"]})

    def test_duplicate_payment_with_missing_source_amount_is_unresolved(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES
                    (20, '2026-01-01 12:08Z', 5, 'yookassa_topup',
                     '{"payment_id":"p3","amount_rub":40}', NULL),
                    (21, '2026-01-01 12:09Z', 5, 'yookassa_topup',
                     '{"payment_id":"p3"}', NULL)
            """)
        reconciliation = self.metric("payment_reconciliation")
        self.assertEqual(reconciliation["duplicate_rows"], 3)
        self.assertEqual(reconciliation["conflicting_amount_keys"], 1)
        self.assertEqual(reconciliation["unresolved_amount_keys"], 2)
        self.assertEqual(reconciliation["deduplicated_recorded_rub"], 100)
        revenue = self.metric("revenue")
        self.assertEqual(revenue["ledger_entries"], 5)
        self.assertEqual(revenue["recorded_rub"], 100)
        self.assertEqual(revenue["unknown_amount_entries"], 2)

    def test_refunds(self):
        self.assertEqual(self.metric("token_refunds")["refunded_tokens"],7)  # baseline 2 + explicit 5-token refund fixture
    def test_cash_refunds(self):
        row=self.metric("cash_refunds")
        self.assertEqual(row["succeeded_refund_count"],1)
        self.assertEqual(row["cash_refunds_rub"],25)
        self.assertEqual(row["shop_account"],"new")
    def test_cash_refund_cohort_requires_matching_confirmed_payment(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.yookassa_payment_intents
                    (payment_id, user_id, tokens, amount_rub, state,
                     provider_status, payment_type, metadata)
                SELECT payment_id, owner_id, 10, 100, 'applied', provider_status, 'topup',
                       jsonb_build_object('yookassa_account', shop_account, 'yookassa_shop_id', shop_id)
                  FROM (VALUES
                      ('refund-cohort-valid',   820101, 'succeeded', 'new',    'cohort-shop'),
                      ('refund-cohort-account', 820102, 'succeeded', 'legacy', 'cohort-shop'),
                      ('refund-cohort-shop',    820103, 'succeeded', 'new',    'other-shop'),
                      ('refund-cohort-missing', 820104, 'succeeded', 'new',    NULL),
                      ('refund-cohort-pending', 820105, 'pending',   'new',    'cohort-shop'),
                      ('refund-cohort-amount',  820106, 'succeeded', 'new',    'cohort-shop')
                  ) AS fixture(payment_id, owner_id, provider_status, shop_account, shop_id)
            """)
            c.execute("""
                INSERT INTO public.yookassa_refunds
                    (refund_id, payment_id, shop_account, shop_id, status, amount,
                     payment_amount, currency, provider_created_at)
                SELECT payment_id || '-refund', payment_id, 'new', 'cohort-shop',
                       'succeeded', 10, payment_amount, 'RUB', '2026-07-07 10:00Z'::timestamptz
                  FROM (VALUES
                      ('refund-cohort-valid', 100), ('refund-cohort-account', 100),
                      ('refund-cohort-shop', 100), ('refund-cohort-missing', 100),
                      ('refund-cohort-pending', 100), ('refund-cohort-amount', 90)
                  ) AS fixture(payment_id, payment_amount)
            """)
            row = c.execute("""
                SELECT succeeded_refund_count, cash_refunds_rub, distinct_customers
                  FROM nabex_analytics.daily_cash_refunds
                 WHERE day_msk = DATE '2026-07-07' AND shop_account = 'new'
            """).fetchone()
            c.rollback()

        self.assertEqual(row, (6, Decimal("60"), 1))

    def test_refund_rpc_is_idempotent_and_preserves_succeeded(self):
        with self.connect() as c:
            row=c.execute("""
                SELECT * FROM public.nabex_upsert_yookassa_refund(
                    'refund-ci-1','payment-ci-1','new','1485446','pending',
                    25.00,100.00,'RUB',NULL,NULL
                )
            """).fetchone()
        self.assertEqual(row[0],"refund-ci-1")
        self.assertFalse(row[1])
        self.assertEqual(row[2],"succeeded")

    def test_refund_rpc_caps_multiple_successful_refunds_at_payment_amount(self):
        import psycopg
        with self.connect() as c:
            c.execute("""
                SELECT * FROM public.nabex_upsert_yookassa_refund(
                    'refund-cap-1','payment-cap-1','new','1485446','succeeded',
                    60.00,100.00,'RUB',NULL,NULL
                )
            """)
            c.execute("""
                SELECT * FROM public.nabex_upsert_yookassa_refund(
                    'refund-cap-2','payment-cap-1','new','1485446','succeeded',
                    35.00,100.00,'RUB',NULL,NULL
                )
            """)
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    SELECT * FROM public.nabex_upsert_yookassa_refund(
                        'refund-cap-3','payment-cap-1','new','1485446','succeeded',
                        10.00,100.00,'RUB',NULL,NULL
                    )
                """)

    def test_refund_rpc_rejects_conflicting_original_payment_amount(self):
        import psycopg
        with self.connect() as c:
            c.execute("""
                SELECT * FROM public.nabex_upsert_yookassa_refund(
                    'refund-origin-1','payment-origin-1','new','1485446','succeeded',
                    60.00,100.00,'RUB',NULL,NULL
                )
            """)
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    SELECT * FROM public.nabex_upsert_yookassa_refund(
                        'refund-origin-2','payment-origin-1','new','1485446','succeeded',
                        45.00,200.00,'RUB',NULL,NULL
                    )
                """)

    def test_refund_rpc_rejects_amount_conflict(self):
        import psycopg
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    SELECT * FROM public.nabex_upsert_yookassa_refund(
                        'refund-ci-1','payment-ci-1','new','1485446','succeeded',
                        26.00,100.00,'RUB',NULL,NULL
                    )
                """)
    def test_cost(self):
        rows = query("provider_estimates", "2026-01-01", "2026-01-02", connect=self.reader)
        estimates_by_model = {row["model"]: row["estimated_provider_usd"] for row in rows}
        self.assertIn("Seedance", estimates_by_model)
        self.assertEqual(estimates_by_model["Seedance"], Decimal("0.2"))

    def test_financial_amount_views_count_only_customers_linked_to_each_amount(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT 21900 + n, '2026-07-08 10:00Z'::timestamptz, -1, 'seedance25_video',
                       CASE WHEN n <= 5 THEN '{"provider_cost_usd":"0.2"}'::jsonb
                            ELSE '{}'::jsonb END,
                       'amount-cohort-charge-' || n,
                       CASE WHEN n <= 5 THEN 830100 ELSE 830100 + n END
                  FROM generate_series(1, 10) AS fixture(n)
            """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT 21910 + n, '2026-07-08 10:00Z'::timestamptz,
                       CASE WHEN n <= 5 THEN 5 WHEN n <= 10 THEN 20 ELSE 3 END,
                       'yookassa_topup',
                       CASE WHEN n <= 5 THEN '{"amount_rub":60}'::jsonb ELSE '{}'::jsonb END,
                       'amount-cohort-payment-' || n,
                       CASE WHEN n <= 5 THEN 830200 WHEN n <= 10 THEN 830201 ELSE 830200 + n END
                  FROM generate_series(1, 15) AS fixture(n)
            """)
            provider = c.execute("""
                SELECT priced_entries, estimated_provider_usd, distinct_customers,
                       priced_distinct_customers
                  FROM nabex_analytics.daily_provider_estimates
                 WHERE day_msk = DATE '2026-07-08' AND model = 'Seedance 2.5'
            """).fetchone()
            revenue = c.execute("""
                SELECT recorded_amount_entries, estimated_amount_entries, unknown_amount_entries,
                       recorded_rub, estimated_rub,
                       distinct_customers, recorded_distinct_customers, estimated_distinct_customers,
                       unknown_amount_distinct_customers
                  FROM nabex_analytics.daily_revenue
                 WHERE day_msk = DATE '2026-07-08' AND reason = 'yookassa_topup'
            """).fetchone()
            reconciliation = c.execute("""
                SELECT priced_payment_keys, deduplicated_recorded_rub,
                       distinct_customers, priced_distinct_customers
                  FROM nabex_analytics.daily_payment_reconciliation
                 WHERE day_msk = DATE '2026-07-08'
            """).fetchone()
            c.rollback()

        self.assertEqual(provider, (5, Decimal("1.0"), 6, 1))
        self.assertEqual(revenue, (5, 5, 5, Decimal("300"), Decimal("1000"), 7, 1, 1, 5))
        self.assertEqual(reconciliation, (5, Decimal("300"), 7, 1))

    def test_provider_usage_metric_exposes_only_aggregate_native_units(self):
        suffix = self._testMethodName
        task_id = f"usage-task-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES ('kie', 'veo3_fast', %s, %s, %s,
                        'veo31_fast_relax_video', '2099-12-30T10:00:00Z')
            """, (task_id, f"job-{suffix}", f"charge-{suffix}"))
            inserted = c.execute("""
                SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    'kie', 'veo3_fast', %s, 35, 'kie_credit', '720p',
                    '2099-12-30T10:05:00Z', 'kie_jobs_recordInfo'
                )
            """, (task_id,)).fetchone()[0]
        rows = query("provider_usage", "2099-12-30", "2099-12-31", connect=self.reader)
        self.assertTrue(inserted)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "kie")
        self.assertEqual(rows[0]["model"], "veo3_fast")
        self.assertEqual(rows[0]["usage_unit"], "kie_credit")
        self.assertEqual(rows[0]["resolution"], "720p")
        self.assertEqual(rows[0]["task_count"], 1)
        self.assertEqual(rows[0]["total_usage"], Decimal("35.000000"))
        self.assertNotIn("provider_task_id", rows[0])
        self.assertNotIn("internal_job_id", rows[0])
        self.assertNotIn("charge_ref", rows[0])

    def test_provider_usage_evidence_is_idempotent_and_conflicts_are_rejected(self):
        import psycopg
        suffix = self._testMethodName
        task_id = f"usage-task-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES ('kie', 'veo3_lite', %s, %s, %s,
                        'veo31_fast_relax_video', '2026-01-02T10:00:00Z')
            """, (task_id, f"job-{suffix}", f"charge-{suffix}"))
        with self.connect() as c:
            first = c.execute("""
                SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    'kie', 'veo3_lite', %s, 35, 'kie_credit', '1080p',
                    '2026-01-02T10:05:00Z', 'kie_jobs_recordInfo'
                )
            """, (task_id,)).fetchone()[0]
        with self.connect() as c:
            replay = c.execute("""
                SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    'kie', 'veo3_lite', %s, 35, 'kie_credit', '1080p',
                    '2026-01-02T10:15:00Z', 'kie_jobs_recordInfo'
                )
            """, (task_id,)).fetchone()[0]
        self.assertTrue(first)
        self.assertFalse(replay)
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                        'kie', 'veo3_lite', %s, 36, 'kie_credit', '1080p',
                        '2026-01-02T10:05:00Z', 'kie_jobs_recordInfo'
                    )
                """, (task_id,))

    def test_provider_usage_evidence_cannot_be_updated_or_deleted(self):
        import psycopg
        suffix = self._testMethodName
        task_id = f"usage-task-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES ('kie', 'veo3_lite', %s, %s, %s,
                        'veo31_fast_relax_video', '2026-01-02T10:00:00Z')
            """, (task_id, f"job-{suffix}", f"charge-{suffix}"))
            c.execute("""
                SELECT nabex_analytics.persist_provider_generation_usage_evidence(
                    'kie', 'veo3_lite', %s, 35, 'kie_credit', '1080p',
                    '2026-01-02T10:05:00Z', 'kie_jobs_recordInfo'
                )
            """, (task_id,))
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    UPDATE nabex_analytics.provider_generation_usage_evidence
                       SET usage_quantity = 0
                     WHERE provider = 'kie' AND provider_task_id = %s
                """, (task_id,))
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    DELETE FROM nabex_analytics.provider_generation_usage_evidence
                     WHERE provider = 'kie' AND provider_task_id = %s
                """, (task_id,))

    def test_provider_evidence_metric_exposes_only_aggregate_latest_status(self):
        suffix = self._testMethodName
        task_success = f"task-{suffix}-success"
        task_unknown = f"task-{suffix}-unknown"
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES
                    ('kie', 'Seedance 2.5', %s, %s, %s, 'seedance25_video', '2026-01-02T10:00:00Z'),
                    ('sunoapi', 'Suno v5', %s, %s, %s, 'workspace_music', '2026-01-02T11:00:00Z')
            """, (
                task_success, f"job-{suffix}-success", f"charge-{suffix}-success",
                task_unknown, f"job-{suffix}-unknown", f"charge-{suffix}-unknown",
            ))
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES
                    ('kie', %s, 'running', '2026-01-02T10:01:00Z', 'worker'),
                    ('kie', %s, 'success', '2026-01-02T10:02:00Z', 'provider_poll')
            """, (task_success, task_success))
        rows = query("provider_evidence", "2026-01-02", "2026-01-03", connect=self.reader)
        by_status = {row["status"]: row["task_count"] for row in rows}
        self.assertEqual(by_status, {"success": 1, "unknown": 1})
        self.assertTrue(all("provider_task_id" not in row for row in rows))
        self.assertTrue(all("internal_job_id" not in row for row in rows))
        self.assertTrue(all("charge_ref" not in row for row in rows))
    def test_provider_evidence_cohort_uses_canonical_owner_and_excludes_ambiguous_link(self):
        suffix = self._testMethodName
        exact_task = f"task-{suffix}-exact"
        ambiguous_task = f"task-{suffix}-ambiguous"
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (301, 999), (302, 301), (402, 401), (403, 401)
            """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (16001, '2026-07-04 10:00Z', -1, 'seedance25_video', '{}', %s, 301),
                    (16002, '2026-07-04 10:01Z', -1, 'seedance25_video', '{}', %s, 401)
            """, (f"charge-{suffix}-exact", f"charge-{suffix}-ambiguous"))
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES
                    ('kie', 'Seedance 2.5', %s, %s, %s, 'seedance25_video', '2026-07-04T10:00:00Z'),
                    ('kie', 'Seedance 2.5', %s, %s, %s, 'seedance25_video', '2026-07-04T10:01:00Z')
            """, (
                exact_task, f"job-{suffix}-exact", f"charge-{suffix}-exact",
                ambiguous_task, f"job-{suffix}-ambiguous", f"charge-{suffix}-ambiguous",
            ))
            row = c.execute("""
                SELECT task_count, distinct_customers
                  FROM nabex_analytics.daily_provider_evidence
                 WHERE day_msk = DATE '2026-07-04'
                   AND provider = 'kie' AND model = 'Seedance 2.5'
                   AND status = 'unknown'
            """).fetchone()
        # Both tasks remain visible, but only the exact-ID-resolved customer
        # contributes to the cohort; the multiply-linked Telegram ID is excluded.
        self.assertEqual(row, (2, 1))

    def test_provider_evidence_cohort_requires_an_unambiguous_token_debit(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                SELECT id, '2026-07-05 10:00Z'::timestamptz, delta_tokens,
                       'seedance25_video', '{}', ref_id, owner_id
                  FROM (VALUES
                      (16011, -1, 'provider-cohort-debit', 810101),
                      (16012,  1, 'provider-cohort-credit', 810102),
                      (16013,  0, 'provider-cohort-zero', 810103),
                      (16014, -1, 'provider-cohort-ambiguous', 810104),
                      (16015,  1, 'provider-cohort-ambiguous', 810104)
                  ) AS fixture(id, delta_tokens, ref_id, owner_id)
            """)
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                SELECT 'kie', 'Seedance 2.5', 'task-' || ref_id, 'job-' || ref_id,
                       ref_id, 'seedance25_video', '2026-07-05 10:00Z'::timestamptz
                  FROM (VALUES ('provider-cohort-debit'), ('provider-cohort-credit'),
                               ('provider-cohort-zero'), ('provider-cohort-ambiguous'))
                       AS fixture(ref_id)
            """)
            row = c.execute("""
                SELECT task_count, distinct_customers
                  FROM nabex_analytics.daily_provider_evidence
                 WHERE day_msk = DATE '2026-07-05'
                   AND provider = 'kie' AND model = 'Seedance 2.5'
                   AND status = 'unknown'
            """).fetchone()
            c.rollback()

        self.assertEqual(row, (4, 1))

    def _insert_provider_evidence(self, *, provider="kie", task_id=None,
                                  charge_ref=None, reason="seedance25_video"):
        suffix = self._testMethodName
        task_id = task_id or f"task-{suffix}"
        charge_ref = charge_ref or f"charge-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_evidence
                    (provider, model, provider_task_id, internal_job_id,
                     charge_ref, charge_reason, source_recorded_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (provider, "Seedance 2.5", task_id, f"job-{suffix}",
                  charge_ref, reason, "2026-01-01T10:00:00Z"))

    def test_provider_evidence_is_inserted_and_status_events_are_append_only(self):
        task_id = f"task-{self._testMethodName}"
        self._insert_provider_evidence(task_id=task_id)
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES ('kie', %s, 'success', '2026-01-01T10:01:00Z', 'provider_callback')
            """, (task_id,))
            row = c.execute("""
                SELECT e.provider, e.provider_task_id, e.internal_job_id,
                       e.charge_ref, e.charge_reason, s.status
                  FROM nabex_analytics.provider_generation_evidence e
                  JOIN nabex_analytics.provider_generation_status_events s
                    USING (provider, provider_task_id)
                 WHERE e.provider = 'kie' AND e.provider_task_id = %s
            """, (task_id,)).fetchone()
        self.assertEqual(row, (
            "kie", task_id,
            f"job-{self._testMethodName}", f"charge-{self._testMethodName}",
            "seedance25_video", "success",
        ))

    def test_provider_evidence_rejects_duplicate_provider_task(self):
        import psycopg
        self._insert_provider_evidence()
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self._insert_provider_evidence(
                task_id=f"task-{self._testMethodName}", charge_ref="charge-other",
                reason="kling3_kie_create"
            )

    def test_provider_evidence_rejects_reused_charge_identity(self):
        import psycopg
        self._insert_provider_evidence()
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self._insert_provider_evidence(
                task_id="task-other",
                charge_ref=f"charge-{self._testMethodName}"
            )

    def test_provider_evidence_mapping_cannot_be_updated_or_deleted(self):
        import psycopg
        self._insert_provider_evidence()
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    UPDATE nabex_analytics.provider_generation_evidence
                       SET model = 'Kling' WHERE provider = 'kie' AND provider_task_id = %s
                """, (f"task-{self._testMethodName}",))
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    DELETE FROM nabex_analytics.provider_generation_evidence
                     WHERE provider = 'kie' AND provider_task_id = %s
                """, (f"task-{self._testMethodName}",))

    def test_provider_status_history_cannot_be_rewritten(self):
        import psycopg
        self._insert_provider_evidence()
        with self.connect() as c:
            c.execute("""
                INSERT INTO nabex_analytics.provider_generation_status_events
                    (provider, provider_task_id, status, observed_at, source)
                VALUES ('kie', %s, 'running', '2026-01-01T10:00:30Z', 'provider_poll')
            """, (f"task-{self._testMethodName}",))
        with self.connect() as c:
            with self.assertRaises(psycopg.errors.RaiseException):
                c.execute("""
                    UPDATE nabex_analytics.provider_generation_status_events
                       SET status = 'success'
                     WHERE provider = 'kie' AND provider_task_id = %s
                """, (f"task-{self._testMethodName}",))

    def test_provider_evidence_store_replay_is_idempotent_in_postgres(self):
        from analytics.provider_evidence_store import persist_generation_evidence
        suffix = self._testMethodName
        task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": f"provider-{suffix}",
        }
        submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": f"job-{suffix}", "charge_ref_id": f"charge-{suffix}",
            "charge_reason": "seedance25_video",
        }
        ledger_row = {
            "ref_id": str(uuid5(NAMESPACE_URL, suffix)),
            "meta": {"ref_tag": f"charge-{suffix}"},
            "created_at": "2026-01-01T09:59:00Z",
        }
        with self.connect() as c:
            first = persist_generation_evidence(
                c, task, submission, ledger_row=ledger_row, observed_at="2026-01-01T10:00:00Z",
                source="provider_callback",
            )
        with self.connect() as c:
            replay = persist_generation_evidence(
                c, task, submission, ledger_row=ledger_row, observed_at="2026-01-01T10:00:00Z",
                source="provider_callback",
            )
            counts = c.execute("""
                SELECT
                    (SELECT count(*) FROM nabex_analytics.provider_generation_evidence
                      WHERE provider_task_id = %s),
                    (SELECT count(*) FROM nabex_analytics.provider_generation_status_events
                      WHERE provider_task_id = %s)
            """, (f"provider-{suffix}", f"provider-{suffix}")).fetchone()
        self.assertTrue(first["inserted"])
        self.assertFalse(replay["inserted"])
        self.assertEqual(counts, (1, 1))

    def test_provider_evidence_pipeline_works_with_execute_only_role(self):
        import json
        from analytics.provider_evidence_pipeline import ingest_provider_generation_evidence

        suffix = self._testMethodName
        task_id = f"pipeline-task-{suffix}"
        charge_tag = f"pipeline-charge-{suffix}"
        charge_uuid = str(uuid5(NAMESPACE_URL, suffix))
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (9001, '2026-01-01T10:00:00Z', -12, 'seedance25_video', %s, %s)
            """, (json.dumps({"ref_tag": charge_tag}), charge_uuid))

        ledger_conn = self.connect()
        ledger_conn.execute("SET ROLE analytics_ledger_reader")
        ledger_conn.commit()
        analytics_conn = self.connect()
        analytics_conn.execute("SET ROLE analytics_evidence_ingest")
        analytics_conn.commit()
        task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": task_id,
        }
        submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": f"job-{suffix}", "charge_ref_id": charge_tag,
            "charge_reason": "seedance25_video",
        }
        try:
            first = ingest_provider_generation_evidence(
                analytics_conn, ledger_conn, task, submission,
                observed_at="2026-01-01T10:01:00Z", source="provider_callback",
            )
            replay = ingest_provider_generation_evidence(
                analytics_conn, ledger_conn, task, submission,
                observed_at="2026-01-01T10:01:00Z", source="provider_callback",
            )
        finally:
            ledger_conn.close()
            analytics_conn.close()

        with self.connect() as c:
            counts = c.execute("""
                SELECT
                    (SELECT count(*) FROM nabex_analytics.provider_generation_evidence
                      WHERE provider_task_id = %s),
                    (SELECT count(*) FROM nabex_analytics.provider_generation_status_events
                      WHERE provider_task_id = %s)
            """, (task_id, task_id)).fetchone()
            privileges = c.execute("""
                SELECT
                    has_function_privilege(
                        'analytics_evidence_ingest',
                        'nabex_analytics.persist_provider_generation_evidence(text,text,text,text,text,text,timestamp with time zone,text,timestamp with time zone,text)',
                        'EXECUTE'
                    ),
                    has_table_privilege('analytics_evidence_ingest',
                        'nabex_analytics.provider_generation_evidence', 'SELECT'),
                    has_table_privilege('analytics_evidence_ingest',
                        'nabex_analytics.provider_generation_evidence', 'INSERT')
            """).fetchone()
        self.assertTrue(first["inserted"])
        self.assertEqual(first["evidence"]["charge_ref"], charge_uuid)
        self.assertFalse(replay["inserted"])
        self.assertEqual(counts, (1, 1))
        with self.connect() as c:
            source_time = c.execute(
                "SELECT source_recorded_at FROM nabex_analytics.provider_generation_evidence WHERE provider_task_id = %s",
                (task_id,),
            ).fetchone()[0]
        self.assertEqual(source_time, datetime(2026, 1, 1, 10, tzinfo=timezone.utc))
        self.assertEqual(privileges, (True, False, False))

    def test_veo_usage_pipeline_works_with_execute_only_ingest_role(self):
        import json
        from analytics.provider_evidence_pipeline import (
            ingest_veo31_fast_relax_provider_usage_evidence,
        )

        suffix = self._testMethodName
        task_id = f"veo-task-{suffix}"
        charge_tag = f"veo-charge-{suffix}"
        charge_uuid = str(uuid5(NAMESPACE_URL, suffix))
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (9002, '2026-01-02T10:00:00Z', -4,
                        'veo31_fast_relax_video', %s, %s)
            """, (json.dumps({
                "ref_tag": charge_tag,
                "origin": "workspace_video",
                "provider": "veo",
                "model": "Veo 3.1 Fast Relax",
                "resolution": "1080p",
            }), charge_uuid))

        ledger_conn = self.connect()
        ledger_conn.execute("SET ROLE analytics_ledger_reader")
        ledger_conn.commit()
        analytics_conn = self.connect()
        analytics_conn.execute("SET ROLE analytics_evidence_ingest")
        analytics_conn.commit()
        try:
            result = ingest_veo31_fast_relax_provider_usage_evidence(
                analytics_conn,
                ledger_conn,
                charge_ref_id=charge_tag,
                internal_job_id=f"job-{suffix}",
                provider_task_id=task_id,
                model="veo3_lite",
                credits_consumed=35,
                resolution="1080p",
                observed_at="2026-01-02T10:05:00Z",
            )
            self.assertTrue(result["inserted"])
            self.assertTrue(result["usage_inserted"])
        finally:
            ledger_conn.close()
            analytics_conn.close()

        with self.connect() as c:
            usage_count, usage = c.execute("""
                SELECT count(*), max(usage_quantity)
                  FROM nabex_analytics.provider_generation_usage_evidence
                 WHERE provider = 'kie' AND provider_task_id = %s
            """, (task_id,)).fetchone()
            privileges = c.execute("""
                SELECT
                    has_table_privilege('analytics_evidence_ingest',
                        'nabex_analytics.provider_generation_usage_evidence', 'SELECT'),
                    has_table_privilege('analytics_evidence_ingest',
                        'nabex_analytics.provider_generation_usage_evidence', 'INSERT'),
                    has_function_privilege('analytics_evidence_ingest',
                        'nabex_analytics.persist_provider_generation_usage_evidence(text,text,text,numeric,text,text,timestamptz,text)',
                        'EXECUTE')
            """).fetchone()
        self.assertEqual((usage_count, usage), (1, Decimal("35.000000")))
        self.assertEqual(privileges, (False, False, True))


    def test_provider_evidence_store_rejects_unmatched_ledger_row(self):
        from analytics.provider_evidence_store import persist_generation_evidence
        suffix = self._testMethodName
        task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": f"provider-{suffix}",
        }
        submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": f"job-{suffix}", "charge_ref_id": f"charge-{suffix}",
            "charge_reason": "seedance25_video",
        }
        wrong_ledger_row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": "not-the-submitted-charge"},
            "created_at": "2026-01-01T09:59:00Z",
        }
        with self.connect() as c:
            with self.assertRaisesRegex(ValueError, "does not match"):
                persist_generation_evidence(
                    c, task, submission, ledger_row=wrong_ledger_row,
                    observed_at="2026-01-01T10:00:00Z",
                    source="provider_callback",
                )

    def test_provider_evidence_store_rejects_charge_ref_collision(self):
        from analytics.provider_evidence_store import (
            EvidenceConflictError, persist_generation_evidence,
        )
        suffix = self._testMethodName
        task = {
            "provider": "KIE", "model": "Seedance 2.5",
            "status": "SUCCESS", "provider_task_id": f"provider-{suffix}",
        }
        submission = {
            "provider": "kie", "model": "Seedance 2.5",
            "job_id": f"job-{suffix}", "charge_ref_id": f"charge-{suffix}",
            "charge_reason": "seedance25_video",
        }
        ledger_row = {
            "ref_id": "8a9d8b5e-3c72-4a2e-8c4a-9c2a6d8d1b11",
            "meta": {"ref_tag": f"charge-{suffix}"},
            "created_at": "2026-01-01T09:59:00Z",
        }
        with self.connect() as c:
            persist_generation_evidence(
                c, task, submission, ledger_row=ledger_row, observed_at="2026-01-01T10:00:00Z",
                source="provider_callback",
            )
        conflicting_task = {**task, "provider_task_id": f"provider-other-{suffix}"}
        conflicting_submission = {
            **submission, "job_id": f"job-other-{suffix}",
            "charge_reason": "kling3_kie_create",
        }
        with self.connect() as c:
            with self.assertRaises(EvidenceConflictError):
                persist_generation_evidence(
                    c, conflicting_task, conflicting_submission, ledger_row=ledger_row,
                    observed_at="2026-01-01T10:01:00Z",
                    source="provider_callback",
                )

    def test_read_only_ledger_lookup_resolves_original_charge_reference(self):
        from analytics.ledger_lookup import fetch_persisted_ledger_evidence
        from uuid import uuid5, NAMESPACE_URL
        suffix = self._testMethodName
        persisted_ref = str(uuid5(NAMESPACE_URL, suffix))
        source_ref = f"charge-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (%s, '2026-01-03T10:00:00Z', -7, 'seedance25_video',
                        %s::jsonb, %s)
            """, (
                1000 + abs(hash(suffix)) % 100000,
                json.dumps({"ref_tag": source_ref}),
                persisted_ref,
            ))
        with self.connect() as c:
            evidence = fetch_persisted_ledger_evidence(
                c, source_ref, "seedance25_video"
            )
        self.assertEqual(evidence["ref_id"], persisted_ref)
        self.assertEqual(evidence["reason"], "seedance25_video")
        self.assertEqual(evidence["delta_tokens"], -7)
        self.assertEqual(evidence["created_at"], datetime(2026, 1, 3, 10, tzinfo=timezone.utc))

    def test_ledger_lookup_uses_column_scoped_read_only_role(self):
        import psycopg
        from analytics.ledger_lookup import fetch_persisted_ledger_evidence
        from uuid import uuid5, NAMESPACE_URL
        suffix = self._testMethodName
        persisted_ref = str(uuid5(NAMESPACE_URL, suffix))
        source_ref = f"charge-{suffix}"
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES (%s, '2026-01-03T10:00:00Z', -7, 'seedance25_video',
                        %s::jsonb, %s)
            """, (
                1000 + abs(hash(suffix)) % 100000,
                json.dumps({"ref_tag": source_ref}),
                persisted_ref,
            ))
        with self.connect() as c:
            c.execute("SET ROLE analytics_ledger_reader")
            c.commit()
            evidence = fetch_persisted_ledger_evidence(
                c, source_ref, "seedance25_video"
            )
        self.assertEqual(evidence["ref_id"], persisted_ref)
        self.assertEqual(evidence["delta_tokens"], -7)

        with self.connect() as c:
            c.execute("SET ROLE analytics_ledger_reader")
            c.commit()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                c.execute(
                    "UPDATE public.bot_balance_ledger SET reason = 'tampered' WHERE ref_id = %s",
                    (persisted_ref,),
                )

    def test_raw_access_denied(self):
        import psycopg
        with self.reader() as c:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with c.transaction():
                    c.execute("SELECT * FROM public.bot_balance_ledger")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with c.transaction():
                    c.execute("SELECT * FROM nabex_analytics.provider_generation_evidence")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with c.transaction():
                    c.execute("SELECT * FROM nabex_analytics.provider_generation_status_events")
    def test_source_schema_preflight_reports_missing_objects_and_type_mismatch(self):
        preflight = (Path(__file__).resolve().parents[1] / "source_schema_preflight.sql").read_text(
            encoding="utf-8"
        )
        with self.connect() as c:
            self.assertEqual(c.execute(preflight).fetchall(), [])
            c.execute("""
                ALTER TABLE public.free_usage_events RENAME TO free_usage_events_preflight_fixture;
                ALTER TABLE public.bot_balance_ledger RENAME TO bot_balance_ledger_preflight_fixture;
                CREATE TABLE public.bot_balance_ledger
                    (LIKE public.bot_balance_ledger_preflight_fixture);
                ALTER TABLE public.bot_balance_ledger DROP COLUMN meta;
                ALTER TABLE public.bot_balance_ledger
                    ALTER COLUMN created_at TYPE timestamp without time zone;
            """)
            findings = c.execute(preflight).fetchall()
            c.rollback()

        self.assertEqual(findings, [
            ("UNEXPECTED_SOURCE_TYPE", "bot_balance_ledger", "created_at",
             "timestamp with time zone", "timestamp without time zone"),
            ("MISSING_SOURCE_COLUMN", "bot_balance_ledger", "meta", "json, jsonb", None),
            ("MISSING_SOURCE_TABLE", "free_usage_events", None, None, None),
        ])

    def test_privilege_audit_reports_effective_grants_and_missing_objects(self):
        audit = (Path(__file__).resolve().parents[1] / "sql/010_privilege_audit.sql").read_text(
            encoding="utf-8"
        )
        with self.connect() as c:
            c.execute("""
                GRANT SELECT (telegram_user_id) ON public.bot_balance_ledger TO nabex_analytics_mcp;
                GRANT SELECT ON nabex_analytics.provider_generation_evidence TO PUBLIC;
                GRANT UPDATE ON nabex_analytics.daily_payment_ledger TO nabex_analytics_mcp;
                GRANT EXECUTE ON FUNCTION nabex_analytics.persist_financial_import_entry(
                    text, text, text, text, jsonb
                ) TO nabex_analytics_mcp;
                REVOKE EXECUTE ON FUNCTION nabex_analytics.consume_query_budget(
                    bytea, text, date, date
                ) FROM nabex_analytics_mcp;
                REVOKE USAGE ON SCHEMA nabex_analytics FROM nabex_analytics_mcp;
                ALTER VIEW nabex_analytics.daily_free_usage RENAME TO daily_free_usage_audit_fixture;
            """)
            report = c.execute(audit)
            findings = set(report.fetchall())
            self.assertTrue(report.nextset())
            views = {name: can_select for _, name, can_select in report.fetchall()}
            c.rollback()

        self.assertIn(("MCP_HAS_RAW_TABLE_PRIVILEGE",
                       "MCP role has SELECT on public.bot_balance_ledger"), findings)
        self.assertIn(("MCP_HAS_RAW_TABLE_PRIVILEGE",
                       "MCP role has SELECT on nabex_analytics.provider_generation_evidence"), findings)
        self.assertIn(("MCP_HAS_NON_SELECT_VIEW_PRIVILEGE",
                       "MCP role has UPDATE on nabex_analytics.daily_payment_ledger"), findings)
        self.assertIn(("MISSING_OR_UNSAFE_VIEW", "nabex_analytics.daily_free_usage is missing"), findings)
        finding_codes = {code for code, _ in findings}
        self.assertIn("MCP_HAS_UNEXPECTED_ANALYTICS_EXECUTE", finding_codes)
        self.assertIn("MCP_MISSING_QUERY_BUDGET_EXECUTE", finding_codes)
        self.assertIn("MCP_MISSING_ANALYTICS_SCHEMA_USAGE", finding_codes)
        self.assertFalse(views["daily_free_usage"])
        self.assertTrue(views["daily_payment_ledger"])
        self.assertTrue(views["daily_provider_usage"])
        self.assertTrue(views["daily_tbank_receipts"])

    def test_analytics_reader_has_select_only_on_approved_views(self):
        with self.connect() as c:
            privileges = c.execute("""
                SELECT
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.client_totals', 'SELECT'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.daily_payment_ledger', 'SELECT'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.daily_revenue', 'INSERT'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.daily_revenue', 'UPDATE'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.daily_revenue', 'DELETE'),
                    has_table_privilege('analytics_test_reader', 'public.bot_balance_ledger', 'SELECT'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.provider_generation_evidence', 'SELECT'),
                    has_table_privilege('analytics_test_reader', 'nabex_analytics.daily_provider_usage', 'SELECT')
            """).fetchone()
        self.assertEqual(privileges, (True, True, False, False, False, False, False, True))

    def test_paid_generation_view_counts_canonical_customers_and_merges_linked_accounts(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (101, 501), (102, 501)
            """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (15001, '2026-07-01 10:00Z', -1, 'seedance25_video', '{}', 'cohort-1', 101),
                    (15002, '2026-07-01 10:01Z', -1, 'seedance25_video', '{}', 'cohort-2', 102),
                    (15003, '2026-07-01 10:02Z', -1, 'seedance25_video', '{}', 'cohort-3', 601),
                    (15004, '2026-07-01 10:03Z', -1, 'seedance25_video', '{}', 'cohort-4', 602),
                    (15005, '2026-07-01 10:04Z', -1, 'seedance25_video', '{}', 'cohort-5', 603),
                    (15006, '2026-07-01 10:05Z', -1, 'seedance25_video', '{}', 'cohort-6', 604)
            """)
        with self.connect() as c:
            row = c.execute("""
                SELECT charge_events, distinct_customers
                  FROM nabex_analytics.daily_paid_generations
                 WHERE day_msk = DATE '2026-07-01' AND model = 'Seedance 2.5'
            """).fetchone()
        # Two workspace accounts linked to the same Telegram identity count once.
        self.assertEqual(row, (6, 5))

    def test_ledger_owner_resolution_prefers_exact_workspace_id_and_rejects_ambiguous_links(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (301, 999), (302, 301), (402, 401), (403, 401)
            """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id, telegram_user_id)
                VALUES
                    (15007, '2026-07-03 10:00Z', -1, 'seedance25_video', '{}', 'exact-wins', 301),
                    (15008, '2026-07-03 10:01Z', -1, 'seedance25_video', '{}', 'ambiguous-link', 401)
            """)
        with self.connect() as c:
            row = c.execute("""
                SELECT charge_events, distinct_customers
                  FROM nabex_analytics.daily_paid_generations
                 WHERE day_msk = DATE '2026-07-03' AND model = 'Seedance 2.5'
            """).fetchone()
        # Exact workspace ID 301 resolves to its own Telegram identity (999),
        # while Telegram ID 401 linked to two accounts is not counted.
        self.assertEqual(row, (2, 1))

    def test_free_usage_view_counts_only_resolved_unique_customer_identities(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (201, 701), (202, 701)
            """)
            c.execute("""
                INSERT INTO public.free_usage_events
                    (created_at, status, telegram_user_id, workspace_account_id)
                VALUES
                    ('2026-07-02 10:00Z', 'completed', 701, 201),
                    ('2026-07-02 10:01Z', 'completed', 701, 202),
                    ('2026-07-02 10:02Z', 'completed', 702, NULL),
                    ('2026-07-02 10:03Z', 'completed', 703, NULL),
                    ('2026-07-02 10:04Z', 'completed', 704, NULL),
                    ('2026-07-02 10:05Z', 'completed', 705, NULL)
            """)
        with self.connect() as c:
            row = c.execute("""
                SELECT completed_free_events, distinct_customers
                  FROM nabex_analytics.daily_free_usage
                 WHERE day_msk = DATE '2026-07-02'
            """).fetchone()
        self.assertEqual(row, (6, 5))

    def test_free_usage_cohort_excludes_missing_accounts_and_conflicting_ids(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (810201, 810211), (810202, NULL)
            """)
            c.execute("""
                INSERT INTO public.free_usage_events
                    (created_at, status, telegram_user_id, workspace_account_id)
                VALUES
                    ('2026-07-06 10:00Z', 'completed', 810211, 810201),
                    ('2026-07-06 10:01Z', 'completed', 810211, NULL),
                    ('2026-07-06 10:02Z', 'completed', NULL,   810202),
                    ('2026-07-06 10:03Z', 'completed', NULL,   810203),
                    ('2026-07-06 10:04Z', 'completed', 810212, 810203),
                    ('2026-07-06 10:05Z', 'completed', 810213, 810201),
                    ('2026-07-06 10:06Z', 'completed', 810214, NULL)
            """)
            row = c.execute("""
                SELECT completed_free_events, distinct_customers
                  FROM nabex_analytics.daily_free_usage
                 WHERE day_msk = DATE '2026-07-06'
            """).fetchone()
            c.rollback()

        self.assertEqual(row, (7, 3))

    def test_duplicate_payments_count_only_fully_resolved_customer_cohorts(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.workspace_accounts (id, telegram_user_id)
                VALUES (800101, 800103), (800102, 800103)
            """)
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, telegram_user_id)
                SELECT id, '2026-08-18 10:00Z'::timestamptz, 5, 'yookassa_topup',
                       jsonb_build_object('payment_id', payment_id, 'amount_rub', 60), owner_id
                  FROM (VALUES
                      (18501, 'cohort-linked', 800101),
                      (18502, 'cohort-linked', 800102),
                      (18503, 'cohort-missing-later', 800104),
                      (18504, 'cohort-missing-later', NULL),
                      (18505, 'cohort-missing-earlier', NULL),
                      (18506, 'cohort-missing-earlier', 800105),
                      (18507, 'cohort-conflict', 800106),
                      (18508, 'cohort-conflict', 800107)
                  ) AS fixture(id, payment_id, owner_id)
            """)
            revenue = c.execute("""
                SELECT recorded_amount_entries, recorded_rub, distinct_customers
                  FROM nabex_analytics.daily_revenue
                 WHERE day_msk = DATE '2026-08-18' AND reason = 'yookassa_topup'
            """).fetchone()
            reconciliation = c.execute("""
                SELECT unique_payment_keys, duplicate_rows, duplicate_distinct_customers,
                       conflicting_amount_keys, conflicting_amount_distinct_customers,
                       priced_payment_keys, priced_distinct_customers,
                       unresolved_amount_keys, unresolved_amount_distinct_customers,
                       deduplicated_recorded_rub, distinct_customers
                  FROM nabex_analytics.daily_payment_reconciliation
                 WHERE day_msk = DATE '2026-08-18'
            """).fetchone()
            c.rollback()

        self.assertEqual(revenue, (4, Decimal("240"), 1))
        self.assertEqual(reconciliation, (4, 4, 1, 0, 0, 4, 1, 0, 0, Decimal("240"), 1))

    def test_paid_generation_view_classifies_known_model_charge_reasons(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES
                    (9, '2026-01-01 13:00Z', -3, 'suno_generation', '{"provider":"suno","model":"V6"}', 'suno-ref'),
                    (10, '2026-01-01 13:01Z', -4, 'kling3_kie_create', '{"provider":"kie","model":"Kling 3.0 - New"}', 'kling-ref'),
                    (11, '2026-01-01 13:02Z', -5, 'seedance25_video', '{"provider_kind":"seedance25"}', 'seedance-ref'),
                    (12, '2026-01-01 13:03Z', -6, 'gpt_image_26', '{"provider":"openai","model":"GPT Image 2.6"}', 'image-ref'),
                    (13, '2026-01-01 13:04Z', 5, 'suno_refund', '{"provider":"suno","model":"V6"}', 'suno-refund')
            """)
        with self.connect() as c:
            rows = c.execute("""
                SELECT model, charge_events, tokens_charged
                  FROM nabex_analytics.daily_paid_generations
                 WHERE day_msk = DATE '2026-01-01'
                 ORDER BY model
            """).fetchall()
        by_model = {row[0]: (row[1], row[2]) for row in rows}
        self.assertEqual(by_model["Suno"], (1, 3))
        self.assertEqual(by_model["Kling"], (1, 4))
        self.assertEqual(by_model["Seedance"], (1, 2))
        self.assertEqual(by_model["Seedance 2.5"], (1, 5))
        self.assertEqual(by_model["GPT Image"], (1, 6))

    def test_kling_hold_is_counted_once_and_rollback_is_not_a_generation(self):
        with self.connect() as c:
            c.execute("""
                INSERT INTO public.bot_balance_ledger
                    (id, created_at, delta_tokens, reason, meta, ref_id)
                VALUES
                    (14, '2026-01-02 13:00Z', -4, 'kling_hold',
                     '{"seconds":5,"mode":"pro"}', 'kling-job-14'),
                    (15, '2026-01-02 13:01Z', 4, 'kling_rollback',
                     '{"error":"provider failed"}', 'kling-job-14')
            """)
        with self.connect() as c:
            rows = c.execute("""
                SELECT charge_events, tokens_charged
                  FROM nabex_analytics.daily_paid_generations
                 WHERE day_msk = DATE '2026-01-02' AND model = 'Kling'
            """).fetchone()
        self.assertEqual(rows, (1, 4))

    def test_charge(self):
        self.assertEqual(self.metric("paid_generations")["tokens_charged"],2)


    def test_financial_import_store_is_idempotent_and_append_only(self):
        import hashlib
        import psycopg
        from analytics.financial_import_store import (
            FinancialImportConflictError, persist_financial_import,
        )
        suffix = self._testMethodName
        document = f"provider-cost-{suffix}.csv"
        raw = f"document:{suffix}"
        digest = hashlib.sha256(raw.encode()).hexdigest()
        entry = {
            "entry_id": f"entry-{suffix}", "provider": "kie",
            "model": "Seedance 2.5", "generation_ref": f"task-{suffix}",
            "amount": "1.25", "currency": "USD",
            "source_document": document,
        }
        with self.connect() as c:
            first = persist_financial_import(
                c, source_kind="provider_cost", source_document=document,
                raw_content=raw, entries=[entry],
            )
        with self.connect() as c:
            replay = persist_financial_import(
                c, source_kind="provider_cost", source_document=document,
                raw_content=raw, entries=[entry],
            )
        self.assertEqual(first["inserted_count"], 1)
        self.assertEqual(replay["replayed_count"], 1)
        with self.connect() as c:
            counts = c.execute("""
                SELECT (SELECT count(*) FROM nabex_analytics.financial_import_documents
                         WHERE source_kind='provider_cost' AND source_document=%s),
                       (SELECT count(*) FROM nabex_analytics.financial_import_entries e
                         JOIN nabex_analytics.financial_import_documents d USING(document_id)
                         WHERE d.source_kind='provider_cost' AND d.source_document=%s)
            """, (document, document)).fetchone()
        self.assertEqual(counts, (1, 1))
        with self.connect() as c:
            changed_entry = {**entry, "amount": "1.26"}
            with self.assertRaises(FinancialImportConflictError):
                persist_financial_import(
                    c, source_kind="provider_cost", source_document=document,
                    raw_content=raw, entries=[changed_entry],
                )
        with self.connect() as c:
            fee_document = f"payment-fee-{suffix}.csv"
            fee_raw = f"fee-document:{suffix}"
            fee_entry = {
                "fee_id": f"fee-{suffix}", "payment_id": f"payment-{suffix}",
                "shop_account": "main", "amount": "0.35", "currency": "RUB",
                "source_document": fee_document,
            }
            fee_result = persist_financial_import(
                c, source_kind="payment_fee", source_document=fee_document,
                raw_content=fee_raw, entries=[fee_entry],
            )
        self.assertEqual(fee_result["inserted_count"], 1)
        with self.connect() as c:
            with self.assertRaises(FinancialImportConflictError):
                persist_financial_import(
                    c, source_kind="provider_cost", source_document=document,
                    raw_content=raw + "-changed", entries=[entry],
                )
        with self.connect() as c:
            c.execute("SET ROLE analytics_financial_ingest")
            c.commit()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                c.execute("SELECT * FROM nabex_analytics.financial_import_entries")
        with self.connect() as c:
            c.execute("SET ROLE analytics_financial_ingest")
            c.commit()
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                c.execute("DELETE FROM nabex_analytics.financial_import_entries")


    def test_financial_import_rejects_same_document_content_under_new_name(self):
        import hashlib
        from analytics.financial_import_store import (
            FinancialImportConflictError, persist_financial_import,
        )
        raw = "same-provider-invoice-content"
        suffix = self._testMethodName
        first_document = f"provider-cost-original-{suffix}.csv"
        renamed_document = f"provider-cost-renamed-{suffix}.csv"
        first_entry = {
            "entry_id": f"original-entry-{suffix}", "provider": "kie",
            "model": "Seedance 2.5", "generation_ref": f"task-original-{suffix}",
            "amount": "1.25", "currency": "USD", "source_document": first_document,
        }
        renamed_entry = {
            **first_entry, "entry_id": f"renamed-entry-{suffix}",
            "generation_ref": f"task-renamed-{suffix}", "source_document": renamed_document,
        }
        with self.connect() as c:
            inserted = persist_financial_import(
                c, source_kind="provider_cost", source_document=first_document,
                raw_content=raw, entries=[first_entry],
            )
        self.assertEqual(inserted["inserted_count"], 1)
        with self.connect() as c:
            with self.assertRaises(FinancialImportConflictError):
                persist_financial_import(
                    c, source_kind="provider_cost", source_document=renamed_document,
                    raw_content=raw, entries=[renamed_entry],
                )
        with self.connect() as c:
            count = c.execute(
                "SELECT count(*) FROM nabex_analytics.financial_import_documents "
                "WHERE source_kind='provider_cost' AND content_sha256=%s",
                (hashlib.sha256(raw.encode()).hexdigest(),),
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_financial_import_serializes_concurrent_replays(self):
        from concurrent.futures import ThreadPoolExecutor
        from uuid import uuid4
        from analytics.financial_import_store import persist_financial_import

        suffix = uuid4().hex
        document = f"concurrent-provider-{suffix}.csv"
        raw = f"concurrent-provider-content:{suffix}"
        entry = {
            "entry_id": f"concurrent-entry-{suffix}",
            "provider": "kie",
            "model": "Seedance 2.5",
            "generation_ref": f"concurrent-task-{suffix}",
            "amount": "1.25",
            "currency": "USD",
            "source_document": document,
        }

        def import_once(_):
            with self.connect() as c:
                return persist_financial_import(
                    c,
                    source_kind="provider_cost",
                    source_document=document,
                    raw_content=raw,
                    entries=[entry],
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(import_once, range(2)))

        self.assertEqual(sum(row["inserted_count"] for row in results), 1)
        self.assertEqual(sum(row["replayed_count"] for row in results), 1)
        with self.connect() as c:
            counts = c.execute(
                """
                SELECT
                    (SELECT count(*) FROM nabex_analytics.financial_import_documents
                     WHERE source_kind='provider_cost' AND source_document=%s),
                    (SELECT count(*) FROM nabex_analytics.financial_import_entries e
                     JOIN nabex_analytics.financial_import_documents d USING(document_id)
                     WHERE d.source_kind='provider_cost' AND d.source_document=%s)
                """,
                (document, document),
            ).fetchone()
        self.assertEqual(counts, (1, 1))

    def test_financial_import_rolls_back_entire_batch_after_mid_batch_failure(self):
        from uuid import uuid4
        from analytics.financial_import_store import persist_financial_import

        suffix = uuid4().hex
        document = f"rollback-provider-{suffix}.csv"
        raw = f"rollback-provider-content:{suffix}"
        entries = [
            {
                "entry_id": f"rollback-entry-a-{suffix}",
                "provider": "kie",
                "model": "Seedance 2.5",
                "generation_ref": f"rollback-task-a-{suffix}",
                "amount": "1.25",
                "currency": "USD",
                "source_document": document,
            },
            {
                "entry_id": f"rollback-entry-b-{suffix}",
                "provider": "kie",
                "model": "Seedance 2.5",
                "generation_ref": f"rollback-task-b-{suffix}",
                "amount": "2.50",
                "currency": "USD",
                "source_document": document,
            },
        ]

        class InterruptAfterFirstWrite:
            def __init__(self, connection):
                self.connection = connection
                self.calls = 0

            def execute(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("simulated interruption after first persisted row")
                return self.connection.execute(*args, **kwargs)

        with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
            with self.connect() as c:
                persist_financial_import(
                    InterruptAfterFirstWrite(c),
                    source_kind="provider_cost",
                    source_document=document,
                    raw_content=raw,
                    entries=entries,
                )

        with self.connect() as c:
            counts = c.execute(
                """
                SELECT
                    (SELECT count(*) FROM nabex_analytics.financial_import_documents
                     WHERE source_kind='provider_cost' AND source_document=%s),
                    (SELECT count(*) FROM nabex_analytics.financial_import_entries e
                     JOIN nabex_analytics.financial_import_documents d USING(document_id)
                     WHERE d.source_kind='provider_cost' AND d.source_document=%s)
                """,
                (document, document),
            ).fetchone()
        self.assertEqual(counts, (0, 0))

