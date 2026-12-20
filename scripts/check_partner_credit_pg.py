"""Offline only. Requires pgserver and psycopg[binary]. Never reads a production DSN."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import socket
import subprocess
import pgserver
import psycopg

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


if __name__ == "__main__":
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
