"""Run against the isolated CI cluster initialized by nb3_billing_fixture.sql."""
import concurrent.futures
import json
import os
import subprocess
import threading
import uuid


def query(sql):
    return subprocess.check_output(
        ["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", sql], text=True
    ).strip()


def race(function, reason, ref):
    barrier = threading.Barrier(8, timeout=15)
    metadata = json.dumps({
        "origin": "workspace_image",
        "model": "nano-banana-3",
        "resolution": "4K",
        "provider": "kie",
        "request_fingerprint": "a" * 64,
    })

    def attempt(_):
        sql = f"""
            BEGIN;
            SET LOCAL ROLE service_role;
            SELECT public.{function}(1, 10, '{reason}', '{ref}', '{metadata}', '{uuid.uuid4()}');
            DO $$ BEGIN PERFORM pg_sleep(0.15); END $$;
            COMMIT;
        """
        barrier.wait()
        return query(sql)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(attempt, range(8)))


def main():
    if os.environ.get("PGDATABASE") != "nb3_disposable" or not os.environ["PGHOST"].startswith("/"):
        raise RuntimeError("Expected local disposable database")
    ref = uuid.uuid4()
    charges = [json.loads(row) for row in race("nabex_wan3_charge_once", "nano_banana_3", ref)]
    assert sum(row["charged"] for row in charges) == 1
    assert sum(row["already_charged"] for row in charges) == 7
    assert len({row["ledger_id"] for row in charges}) == 1
    balance = "SELECT balance_tokens FROM bot_user_balance WHERE telegram_user_id=1"
    assert query(balance) == "90"
    refunds = race("nabex_seedance25_refund_once", "nano_banana_3_refund", ref)
    assert sorted(refunds) == ["f"] * 7 + ["t"]
    assert query(balance) == "100"
    assert query(f"SELECT delta_tokens FROM bot_balance_ledger WHERE ref_id='{ref}' ORDER BY 1") == "-10\n10"
    print("8 concurrent debits, 8 concurrent refunds: one debit, one refund, 100 -> 90 -> 100")


if __name__ == "__main__":
    main()
