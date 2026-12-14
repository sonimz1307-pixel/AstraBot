"""PostgreSQL integration test for the partner refund migration.

Runs only against the isolated NABEX_TEST_DSN database service used by CI. It creates
and drops a disposable database; it never connects to a configured NABEX environment.
"""
import os
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "sql/20261214_partner_commission_refunds.sql"

FIXTURE = r"""
CREATE TABLE public.partner_commissions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    partner_user_id bigint NOT NULL,
    referred_user_id bigint NOT NULL,
    referral_id uuid NOT NULL,
    source_payment_id text NOT NULL UNIQUE,
    payment_provider text NOT NULL,
    payment_amount_rub numeric(18,2) NOT NULL CHECK (payment_amount_rub > 0),
    purchased_tokens integer NOT NULL,
    commission_percent numeric(6,2) NOT NULL,
    commission_amount_rub numeric(18,2) NOT NULL CHECK (commission_amount_rub >= 0),
    period_days integer NOT NULL,
    status text NOT NULL CHECK (status IN ('approved', 'cancelled')),
    meta jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.partner_balances (
    partner_user_id bigint PRIMARY KEY,
    earned_total_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (earned_total_rub >= 0),
    available_balance_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (available_balance_rub >= 0),
    pending_payout_balance_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (pending_payout_balance_rub >= 0),
    paid_total_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (paid_total_rub >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.partner_payouts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    partner_user_id bigint NOT NULL,
    amount_rub numeric(18,2) NOT NULL CHECK (amount_rub > 0),
    status text NOT NULL CHECK (status IN ('pending', 'processing', 'paid', 'rejected')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION public.partner_apply_topup_commission(
    p_referred_user_id bigint,
    p_source_payment_id text,
    p_payment_amount_rub numeric,
    p_purchased_tokens integer,
    p_payment_provider text,
    p_meta jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_partner_user_id bigint := 9000 + p_referred_user_id;
    v_commission numeric(18,2) := round(p_payment_amount_rub * 0.10, 2);
    v_inserted integer;
BEGIN
    INSERT INTO public.partner_balances (partner_user_id)
    VALUES (v_partner_user_id)
    ON CONFLICT (partner_user_id) DO NOTHING;

    INSERT INTO public.partner_commissions (
        partner_user_id, referred_user_id, referral_id, source_payment_id,
        payment_provider, payment_amount_rub, purchased_tokens, commission_percent,
        commission_amount_rub, period_days, status, meta
    ) VALUES (
        v_partner_user_id, p_referred_user_id, gen_random_uuid(), p_source_payment_id,
        p_payment_provider, p_payment_amount_rub, coalesce(p_purchased_tokens, 0), 10,
        v_commission, 365, 'approved', coalesce(p_meta, '{}'::jsonb)
    )
    ON CONFLICT (source_payment_id) DO NOTHING;

    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    IF v_inserted = 0 THEN
        RETURN jsonb_build_object('ok', true, 'duplicate', true);
    END IF;

    UPDATE public.partner_balances
       SET earned_total_rub = earned_total_rub + v_commission,
           available_balance_rub = available_balance_rub + v_commission,
           updated_at = now()
     WHERE partner_user_id = v_partner_user_id;

    RETURN jsonb_build_object('ok', true, 'partner_user_id', v_partner_user_id,
                              'commission_amount_rub', v_commission);
END;
$$;

GRANT EXECUTE ON FUNCTION public.partner_apply_topup_commission(bigint,text,numeric,integer,text,jsonb)
    TO service_role;
"""


@unittest.skipUnless(os.getenv("NABEX_TEST_DSN"), "isolated PostgreSQL CI DSN is not configured")
class PartnerRefundPostgresTests(unittest.TestCase):
    def test_refund_reconciliation_debt_and_payout_guards(self):
        dsn = os.environ["NABEX_TEST_DSN"]
        params = conninfo_to_dict(dsn)
        database_name = "partner_refund_" + uuid4().hex[:12]
        admin_dsn = dsn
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

                def topup(user_id, payment_id, provider="yookassa"):
                    conn.execute(
                        "SELECT public.partner_apply_topup_commission_v2(%s,%s,%s,%s,%s,%s::jsonb)",
                        (user_id, payment_id, Decimal("100.00"), 100, provider, "{}"),
                    ).fetchone()

                def refund(provider, account, refund_id, payment_id, amount, payment_amount="100.00"):
                    return conn.execute(
                        """SELECT public.partner_record_payment_refund(
                            %s,%s,%s,%s,%s,%s,'RUB','succeeded','{}'::jsonb
                        )""",
                        (provider, account, refund_id, payment_id, Decimal(amount), Decimal(payment_amount)),
                    ).fetchone()[0]

                def balance(partner_id):
                    return conn.execute(
                        """SELECT earned_total_rub, available_balance_rub, reversal_debt_rub
                             FROM public.partner_balances WHERE partner_user_id=%s""",
                        (partner_id,),
                    ).fetchone()

                # Partial and repeated YooKassa refunds reverse only the new commission delta.
                topup(1, "yk-partial")
                first = refund("yookassa", "10001", "refund-1", "yk-partial", "25.00")
                self.assertEqual(Decimal(str(first["reversed_now_rub"])), Decimal("2.50"))
                self.assertEqual(balance(9001), (Decimal("7.50"), Decimal("7.50"), Decimal("0.00")))
                duplicate = refund("yookassa", "10001", "refund-1", "yk-partial", "25.00")
                self.assertEqual(Decimal(str(duplicate["reversed_now_rub"])), Decimal("0.00"))
                self.assertEqual(balance(9001), (Decimal("7.50"), Decimal("7.50"), Decimal("0.00")))
                full = refund("yookassa", "10001", "refund-2", "yk-partial", "75.00")
                self.assertEqual(Decimal(str(full["commission_reversed_rub"])), Decimal("10.00"))
                self.assertEqual(balance(9001), (Decimal("0.00"), Decimal("0.00"), Decimal("0.00")))
                self.assertEqual(
                    conn.execute("SELECT status FROM partner_commissions WHERE source_payment_id='yk-partial'").fetchone()[0],
                    "cancelled",
                )

                # A refund arriving before the partner queue event is retained and applied later.
                pending = refund("yookassa", "10001", "refund-early", "yk-late", "50.00")
                self.assertTrue(pending["pending_commission"])
                topup(2, "yk-late")
                self.assertEqual(balance(9002), (Decimal("5.00"), Decimal("5.00"), Decimal("0.00")))

                # T-Bank cumulative snapshots are stable and apply only the incremental difference.
                topup(3, "tb-order-3", "tbank")
                snap1 = conn.execute(
                    """SELECT public.partner_record_payment_refund_snapshot(
                        'primary','cumulative-2500','tb-order-3',25.00,100.00,'RUB','{}'::jsonb
                    )"""
                ).fetchone()[0]
                self.assertEqual(Decimal(str(snap1["commission_reversed_rub"])), Decimal("2.50"))
                snap1_retry = conn.execute(
                    """SELECT public.partner_record_payment_refund_snapshot(
                        'primary','cumulative-2500','tb-order-3',25.00,100.00,'RUB','{}'::jsonb
                    )"""
                ).fetchone()[0]
                self.assertEqual(Decimal(str(snap1_retry["reversed_now_rub"])), Decimal("0.00"))
                snap2 = conn.execute(
                    """SELECT public.partner_record_payment_refund_snapshot(
                        'primary','cumulative-6000','tb-order-3',60.00,100.00,'RUB','{}'::jsonb
                    )"""
                ).fetchone()[0]
                self.assertEqual(Decimal(str(snap2["commission_reversed_rub"])), Decimal("6.00"))
                snap3 = conn.execute(
                    """SELECT public.partner_record_payment_refund_snapshot(
                        'primary','cumulative-10000','tb-order-3',100.00,100.00,'RUB','{}'::jsonb
                    )"""
                ).fetchone()[0]
                self.assertEqual(Decimal(str(snap3["commission_reversed_rub"])), Decimal("10.00"))
                self.assertEqual(balance(9003), (Decimal("0.00"), Decimal("0.00"), Decimal("0.00")))

                # Debt created after a commission was paid is recovered from future earnings.
                topup(4, "yk-debt")
                conn.execute(
                    "UPDATE public.partner_balances SET available_balance_rub=0, paid_total_rub=10 WHERE partner_user_id=9004"
                )
                refund("yookassa", "10001", "refund-debt", "yk-debt", "100.00")
                self.assertEqual(balance(9004), (Decimal("0.00"), Decimal("0.00"), Decimal("10.00")))
                topup(4, "yk-future")
                self.assertEqual(balance(9004), (Decimal("10.00"), Decimal("0.00"), Decimal("0.00")))
                refund("yookassa", "10001", "refund-future", "yk-future", "100.00")
                self.assertEqual(balance(9004), (Decimal("0.00"), Decimal("0.00"), Decimal("10.00")))

                # Existing payout cannot be marked paid while debt is outstanding.
                topup(5, "yk-payout-debt")
                payout_id = conn.execute(
                    """INSERT INTO public.partner_payouts(partner_user_id,amount_rub,status)
                       VALUES (9005,10,'pending') RETURNING id"""
                ).fetchone()[0]
                conn.execute(
                    "UPDATE public.partner_balances SET available_balance_rub=0, paid_total_rub=10 WHERE partner_user_id=9005"
                )
                refund("yookassa", "10001", "refund-payout-debt", "yk-payout-debt", "100.00")
                with self.assertRaises(psycopg.errors.RaiseException):
                    conn.execute("UPDATE public.partner_payouts SET status='paid' WHERE id=%s", (payout_id,))
                # Simulate the existing reject-payout RPC returning held funds to available.
                conn.execute(
                    "UPDATE public.partner_balances SET available_balance_rub=10, pending_payout_balance_rub=0 WHERE partner_user_id=9005"
                )
                conn.execute("UPDATE public.partner_payouts SET status='rejected' WHERE id=%s", (payout_id,))
                self.assertEqual(balance(9005), (Decimal("0.00"), Decimal("0.00"), Decimal("0.00")))
        finally:
            with psycopg.connect(admin_dsn, autocommit=True) as admin:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid <> pg_backend_pid()",
                    (database_name,),
                )
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name)))


if __name__ == "__main__":
    unittest.main()
