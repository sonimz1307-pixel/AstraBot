"""Isolated PostgreSQL test for concurrent partner commission retries.

Uses only a disposable database created from NABEX_TEST_DSN. It never connects to
a configured NABEX staging or production database.
"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "sql/20261216_partner_topup_idempotency_guard.sql"

FIXTURE = r"""
CREATE TABLE public.partner_commissions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    partner_user_id bigint NOT NULL,
    referred_user_id bigint NOT NULL,
    source_payment_id text NOT NULL,
    payment_provider text NOT NULL,
    payment_amount_rub numeric(18,2) NOT NULL,
    purchased_tokens integer NOT NULL,
    commission_amount_rub numeric(18,2) NOT NULL,
    CONSTRAINT partner_commissions_source_payment_id_key UNIQUE (source_payment_id)
);

CREATE TABLE public.partner_balances (
    partner_user_id bigint PRIMARY KEY,
    earned_total_rub numeric(18,2) NOT NULL DEFAULT 0,
    available_balance_rub numeric(18,2) NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- This deliberately mirrors the deployed RPC's check-then-insert sequence.
-- The short sleep makes two concurrent sessions pass the initial SELECT before
-- either one attempts the unique insert, reproducing the race deterministically.
CREATE OR REPLACE FUNCTION public.partner_apply_topup_commission(
    p_referred_user_id bigint,
    p_source_payment_id text,
    p_payment_amount_rub numeric,
    p_purchased_tokens integer,
    p_payment_provider text,
    p_meta jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $legacy$
DECLARE
    v_existing record;
    v_partner_user_id bigint := 9000 + p_referred_user_id;
    v_commission numeric(18,2) := round(p_payment_amount_rub * 0.10, 2);
    v_commission_id uuid;
BEGIN
    IF p_source_payment_id IS NULL OR length(btrim(p_source_payment_id)) = 0 THEN
        RETURN jsonb_build_object('ok', false, 'reason', 'bad_source_payment_id');
    END IF;

    SELECT id, partner_user_id, referred_user_id, payment_provider,
           payment_amount_rub, purchased_tokens, commission_amount_rub
      INTO v_existing
      FROM public.partner_commissions
     WHERE source_payment_id = p_source_payment_id
     LIMIT 1;

    IF FOUND THEN
        RETURN jsonb_build_object(
            'ok', true,
            'duplicate', true,
            'commission_id', v_existing.id,
            'partner_user_id', v_existing.partner_user_id,
            'commission_amount_rub', v_existing.commission_amount_rub
        );
    END IF;

    PERFORM pg_sleep(0.25);

    INSERT INTO public.partner_balances (partner_user_id)
    VALUES (v_partner_user_id)
    ON CONFLICT (partner_user_id) DO NOTHING;

    INSERT INTO public.partner_commissions (
        partner_user_id, referred_user_id, source_payment_id, payment_provider,
        payment_amount_rub, purchased_tokens, commission_amount_rub
    ) VALUES (
        v_partner_user_id, p_referred_user_id, btrim(p_source_payment_id),
        p_payment_provider, p_payment_amount_rub, p_purchased_tokens, v_commission
    )
    RETURNING id INTO v_commission_id;

    UPDATE public.partner_balances
       SET earned_total_rub = earned_total_rub + v_commission,
           available_balance_rub = available_balance_rub + v_commission,
           updated_at = now()
     WHERE partner_user_id = v_partner_user_id;

    RETURN jsonb_build_object(
        'ok', true,
        'commission_id', v_commission_id,
        'partner_user_id', v_partner_user_id,
        'commission_amount_rub', v_commission
    );
END;
$legacy$;
"""


@unittest.skipUnless(os.getenv("NABEX_TEST_DSN"), "isolated PostgreSQL CI DSN is not configured")
class PartnerTopupIdempotencyPostgresTests(unittest.TestCase):
    def test_sequential_and_concurrent_retries_credit_once(self):
        admin_dsn = os.environ["NABEX_TEST_DSN"]
        params = conninfo_to_dict(admin_dsn)
        database_name = "partner_topup_" + uuid4().hex[:12]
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

            def call(payment_id, referred_user_id, amount="100.00", tokens=100, provider="yookassa"):
                with psycopg.connect(test_dsn, autocommit=True) as conn:
                    return conn.execute(
                        """
                        SELECT public.partner_apply_topup_commission_guarded(
                            %s, %s, %s, %s, %s, %s::jsonb
                        )
                        """,
                        (referred_user_id, payment_id, amount, tokens, provider, "{}"),
                    ).fetchone()[0]

            # Sequential retry: the existing pre-check returns duplicate successfully.
            first = call("sequential-payment", 1)
            second = call("sequential-payment", 1)
            self.assertTrue(first["ok"])
            self.assertTrue(second["ok"])
            self.assertTrue(second["duplicate"])

            # Concurrent retry: both calls pass the legacy pre-check, but only one
            # commission insert and one balance increment may commit.
            barrier = Barrier(2)

            def concurrent_call():
                barrier.wait(timeout=5)
                return call("concurrent-payment", 2)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: concurrent_call(), range(2)))

            self.assertTrue(all(result["ok"] for result in results))
            self.assertEqual(sum(bool(result.get("duplicate")) for result in results), 1)

            with psycopg.connect(test_dsn) as conn:
                commission_count = conn.execute(
                    "SELECT count(*) FROM public.partner_commissions WHERE source_payment_id='sequential-payment'"
                ).fetchone()[0]
                concurrent_count = conn.execute(
                    "SELECT count(*) FROM public.partner_commissions WHERE source_payment_id='concurrent-payment'"
                ).fetchone()[0]
                sequential_balance = conn.execute(
                    "SELECT earned_total_rub, available_balance_rub FROM public.partner_balances WHERE partner_user_id=9001"
                ).fetchone()
                concurrent_balance = conn.execute(
                    "SELECT earned_total_rub, available_balance_rub FROM public.partner_balances WHERE partner_user_id=9002"
                ).fetchone()

            self.assertEqual(commission_count, 1)
            self.assertEqual(concurrent_count, 1)
            self.assertEqual(tuple(map(str, sequential_balance)), ("10.00", "10.00"))
            self.assertEqual(tuple(map(str, concurrent_balance)), ("10.00", "10.00"))
            # Existing payment ID with a changed immutable payload must fail closed.
            conflicts = [
                call("sequential-payment", 999),
                call("sequential-payment", 1, amount="101.00"),
                call("sequential-payment", 1, tokens=101),
                call("sequential-payment", 1, provider="tbank"),
            ]
            for conflict in conflicts:
                self.assertFalse(conflict["ok"])
                self.assertEqual(conflict["reason"], "payment_identity_payload_conflict")

            with psycopg.connect(test_dsn) as conn:
                unchanged = conn.execute(
                    "SELECT earned_total_rub, available_balance_rub FROM public.partner_balances WHERE partner_user_id=9001"
                ).fetchone()
            self.assertEqual(tuple(map(str, unchanged)), ("10.00", "10.00"))

        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid <> pg_backend_pid()",
                    (database_name,),
                )
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name)))


if __name__ == "__main__":
    unittest.main()
