"""Offline only. Uses a disposable local PostgreSQL DSN or optional pgserver; never reads production."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import os
import socket
import subprocess
import psycopg
from psycopg.conninfo import conninfo_to_dict

FIXTURE = """
CREATE TABLE public.bot_balance_ledger(
    id uuid primary key, telegram_user_id bigint, delta_tokens integer,
    reason text, ref_id uuid
);
CREATE TABLE wallet(uid bigint primary key, balance bigint);
CREATE FUNCTION public.nabex_balance_change(p_user_id bigint, p_delta integer,
    p_reason text, p_ref_id uuid, p_meta jsonb, p_ledger_id uuid)
RETURNS jsonb LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.wallet VALUES(p_user_id,p_delta)
        ON CONFLICT(uid) DO UPDATE SET balance=wallet.balance+excluded.balance;
    IF current_setting('fixture.fail',true) IS DISTINCT FROM 'missing' THEN
        INSERT INTO public.bot_balance_ledger VALUES(p_ledger_id,p_user_id,p_delta,p_reason,p_ref_id);
    END IF;
    RETURN jsonb_build_object('ok',coalesce(current_setting('fixture.fail',true),'') <> 'reject',
                              'ledger_id',p_ledger_id);
END $$;
"""


def check_verified(db):
    db.execute("""
        CREATE TABLE partner_referrals(partner_user_id bigint,referred_user_id bigint);
        INSERT INTO partner_referrals VALUES (41,42);
        CREATE TABLE partner_commissions(id uuid,partner_user_id bigint,referred_user_id bigint,
            payment_provider text,source_payment_id text,payment_amount_rub numeric,
            purchased_tokens integer,status text,commission_amount_rub numeric);
        CREATE TABLE nabex_tbank_orders(id uuid,user_id bigint,bank_payment_id text,state text,plan_code text,
            amount_kopecks bigint,tokens integer);
        CREATE TABLE yookassa_payment_intents(payment_id text,user_id bigint,state text,
            provider_status text,payment_type text,plan_code text,amount_rub numeric,tokens integer);
    """)
    db.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
                EXECUTE 'CREATE ROLE anon';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
                EXECUTE 'CREATE ROLE authenticated';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
                EXECUTE 'CREATE ROLE service_role';
            END IF;
        END
        $roles$;
    """)
    db.execute(Path(__file__).with_name("partner_verified_purchase.sql").read_text())
    for provider in ("tbank", "yookassa"):
        cid = uuid4()
        order_id = uuid4() if provider == "tbank" else None
        payment_id = f"tb-payment-{uuid4().hex}" if provider == "tbank" else f"yk-payment-{uuid4().hex}"
        source = ("tb-" + str(order_id)) if provider == "tbank" else payment_id
        db.execute("""INSERT INTO partner_rewards_private.settlement VALUES
            (%s,%s,%s,%s,41,42,61,62,12345,105,50,0,true,'confirmed',%s)""",
            (cid, provider, payment_id, order_id, uuid4()))
        db.execute("""INSERT INTO partner_commissions VALUES
            (%s,41,42,%s,%s,123.45,155,'confirmed',12.35)""", (cid, provider, source))
        if provider == "tbank":
            db.execute("INSERT INTO nabex_tbank_orders VALUES (%s,42,%s,'applied',NULL,12345,155)", (order_id, payment_id))
            changes = ["UPDATE nabex_tbank_orders SET plan_code='monthly'",
                       "UPDATE nabex_tbank_orders SET amount_kopecks=12344"]
        else:
            db.execute("""INSERT INTO yookassa_payment_intents VALUES
                (%s,42,'applied','succeeded','topup',NULL,123.45,155)""", (payment_id,))
            changes = ["UPDATE yookassa_payment_intents SET payment_type='subscription'",
                       "UPDATE yookassa_payment_intents SET provider_status='refunded'"]
        db.execute(
            """INSERT INTO partner_rewards_private.provider_refund_evidence
               (provider,payment_id,provider_status,currency,gross_amount_kop,
                refunded_amount_kop,verified_at,provider_updated_at)
               VALUES (%s,%s,%s,'RUB',12345,0,now(),now())""",
            (provider, payment_id, "CONFIRMED" if provider == "tbank" else "succeeded"),
        )
        evidence_changes = [
            "UPDATE partner_rewards_private.provider_refund_evidence SET provider_status='refunded'",
            "UPDATE partner_rewards_private.provider_refund_evidence SET refunded_amount_kop=1",
            "UPDATE partner_rewards_private.provider_refund_evidence SET gross_amount_kop=12344",
            "UPDATE partner_rewards_private.provider_refund_evidence SET verified_at=now()-interval '6 minutes'",
            "UPDATE partner_rewards_private.provider_refund_evidence SET verified_at=now()+interval '1 minute'",
        ]
        query = "SELECT * FROM partner_rewards_private.credit_verified(%s)"
        for mutation in changes + evidence_changes + [
            "UPDATE partner_rewards_private.settlement SET cash_excluded=false",
            "UPDATE partner_rewards_private.settlement SET refund_kop=1",
            "UPDATE partner_referrals SET partner_user_id=40",
            "UPDATE partner_commissions SET purchased_tokens=156",
            "UPDATE partner_commissions SET status='cancelled'",
            "INSERT INTO partner_commissions SELECT gen_random_uuid(),43,42,payment_provider,"
            "source_payment_id,123.45,155,'confirmed',12.35 FROM partner_commissions",
        ]:
            try:
                with db.transaction():
                    db.execute(mutation)
                    db.execute(query, (cid,))
            except (psycopg.errors.NoDataFound, psycopg.errors.RaiseException):
                pass
            else:
                raise AssertionError(mutation)
        receipt = db.execute(query, (cid,)).fetchone()
        assert receipt == db.execute(query, (cid,)).fetchone()
        assert receipt[1] == (10 if provider == "tbank" else 11)
    assert db.execute("SELECT balance FROM wallet WHERE uid=61").fetchone() == (21,)
    assert db.execute("SELECT count(*) FROM public.bot_balance_ledger WHERE telegram_user_id=61").fetchone() == (2,)
    print("PASS both providers, bonus exclusion, replay, 13 rejected cases per provider")


def check_summary(db):
    db.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
                EXECUTE 'CREATE ROLE anon';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
                EXECUTE 'CREATE ROLE authenticated';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
                EXECUTE 'CREATE ROLE service_role';
            END IF;
        END
        $roles$;
        CREATE TABLE public.partner_payouts(partner_user_id bigint,status text);
        CREATE TABLE public.workspace_accounts(id bigint, telegram_user_id bigint);
        INSERT INTO public.workspace_accounts VALUES(41,81);
    """)
    db.execute(Path(__file__).with_name("partner_reward_summary.sql").read_text())

    def summary(channel="workspace", uid=41):
        return db.execute("SELECT public.nabex_partner_reward_summary(%s,%s)", (channel, uid)).fetchone()[0]

    pending = {"status": "review"}
    assert summary() == pending
    db.execute("INSERT INTO partner_rewards_private.reviewed_accounts VALUES (41,61,81,2,210,now())")
    db.execute("SET ROLE service_role")
    expected = dict(status="ready", credited_tokens=21, earned_tokens=21, carry_tenths=0)
    assert summary() == summary("telegram", 81) == expected
    assert summary("telegram", 41) == summary("workspace", 81) == pending
    db.execute("RESET ROLE")
    for role in ("anon", "authenticated"):
        db.execute("SET ROLE " + role)
        try:
            summary()
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("unapproved access")
        finally:
            db.execute("RESET ROLE")
    for change in (
        "DELETE FROM public.bot_balance_ledger WHERE telegram_user_id=61",
        "UPDATE partner_rewards_private.reviewed_accounts SET expected_count=3",
        "UPDATE partner_rewards_private.carry SET tenths=1 WHERE account_id=61",
        "UPDATE partner_rewards_private.settlement SET refund_kop=1",
        "UPDATE public.partner_commissions SET status='cancelled'",
        "INSERT INTO public.partner_payouts VALUES (41,'processing')",
    ):
        with db.transaction(force_rollback=True):
            db.execute(change)
            assert summary() == summary("telegram",81) == pending, change
    db.execute("DELETE FROM public.workspace_accounts")
    assert summary("telegram",81) == pending
    print("PASS site and Telegram totals, restricted access, incomplete ledger and unlink")


def run(dsn):
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(FIXTURE)
        db.execute(Path(__file__).with_name("partner_credit_candidate.sql").read_text())

        def stage(qty, uid=1, payment=None):
            cid = uuid4()
            db.execute("INSERT INTO partner_rewards_private.approved "
                       "VALUES (%s,'tbank',%s,%s,999,%s,default)",
                       (cid, payment or uuid4(), uid, qty))
            return cid

        def credit(cid):
            with psycopg.connect(dsn, options="-c statement_timeout=10000") as client:
                return client.execute("SELECT * FROM partner_rewards_private.credit(%s)", (cid,)).fetchone()

        def totals():
            return db.execute("""SELECT (SELECT sum(balance) FROM wallet),
                (SELECT count(*) FROM public.bot_balance_ledger),
                (SELECT count(*) FROM partner_rewards_private.receipts),
                (SELECT sum(tenths) FROM partner_rewards_private.carry)""").fetchone()

        payment = uuid4()
        first = stage(107, payment=payment)
        with ThreadPoolExecutor(12) as pool:
            receipts = list(pool.map(credit, [first] * 24))
            assert len(set(receipts)) == 1 and totals() == (10, 1, 1, 7)
            assert credit(first) == receipts[0]  # lost response after commit
            purchases = [stage(1) for _ in range(13)]
            list(pool.map(credit, purchases))
            assert totals() == (12, 3, 14, 0), totals()
        print("PASS concurrent retries, replay and fractional carry")

        for qty, uid, pid, error in [(100, 2, payment, psycopg.errors.UniqueViolation),
                                     (100, 999, None, psycopg.errors.CheckViolation),
                                     (0, 1, None, psycopg.errors.CheckViolation)]:
            try:
                stage(qty, uid, pid)
            except error:
                continue
            raise AssertionError("invalid input accepted")
        try:
            credit(uuid4())
        except psycopg.errors.NoDataFound:
            pass
        else:
            raise AssertionError("unknown approval accepted")
        print("PASS payment uniqueness, self-referral, zero and missing approval")

        next_id = stage(39, 2)
        for failure in ("reject", "missing"):
            db.execute("SELECT set_config('fixture.fail', %s, false)", (failure,))
            try:
                db.execute("SELECT * FROM partner_rewards_private.credit(%s)", (next_id,))
            except psycopg.errors.RaiseException as exc:
                assert 'confirmation missing' in str(exc)
            else:
                raise AssertionError("invalid ledger accepted")
            assert totals() == (12, 3, 14, 0)
        credit(next_id)
        assert totals() == (15, 4, 15, 9)
        print("PASS atomic rollback and retry")
        db.execute("RESET fixture.fail")
        check_verified(db)
        check_summary(db)


if __name__ == "__main__":
    test_dsn = os.getenv("NABEX_PARTNER_CREDIT_TEST_DSN", "").strip()
    if test_dsn:
        settings = conninfo_to_dict(test_dsn)
        host = str(settings.get("host") or "").strip().lower()
        database = str(settings.get("dbname") or "").strip().lower()
        if host not in {"127.0.0.1", "localhost"} or "test" not in database:
            raise RuntimeError("NABEX_PARTNER_CREDIT_TEST_DSN must target a local disposable test database")
        run(test_dsn)
    else:
        import pgserver

        with TemporaryDirectory() as tmp:
            pg = Path(pgserver.__file__).parent / "pginstall" / "bin"
            data = Path(tmp) / "data"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            subprocess.run([pg / "initdb", "-D", data, "-U", "postgres", "-A", "trust",
                            "--no-locale", "-E", "UTF8"], check=True, stdout=subprocess.DEVNULL)
            ctl = [pg / "pg_ctl", "-D", data]
            subprocess.run(ctl + ["-l", Path(tmp) / "pg.log", "-o",
                                  f"-k '' -h 127.0.0.1 -p {port}", "start"], check=True)
            try:
                dsn = f"host=127.0.0.1 port={port} user=postgres dbname=postgres"
                with psycopg.connect(dsn) as db:
                    if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != data.resolve():
                        raise RuntimeError("unexpected database")
                run(dsn)
            finally:
                subprocess.run(ctl + ["stop"], check=True)
