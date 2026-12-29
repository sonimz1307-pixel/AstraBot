"""Run billing races against the disposable local PostgreSQL started by CI."""
from concurrent.futures import ThreadPoolExecutor
from os import environ
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg


ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "sql"


def verify():
    socket_dir = Path(environ["PGHOST"])
    if not socket_dir.is_absolute() or not (socket_dir / ".s.PGSQL.5432").is_socket():
        raise RuntimeError("An isolated local Unix-socket PostgreSQL is required")

    def connect():
        return psycopg.connect(
            host=str(socket_dir), port=5432, dbname="nbp_disposable",
            autocommit=True, connect_timeout=5,
        )

    def value(statement, *parameters):
        with connect() as conn:
            return conn.execute(statement, parameters).fetchone()[0]

    def simultaneous(calls):
        barrier = Barrier(len(calls))

        def invoke(entry):
            statement, parameters, expected_rejection = entry
            with connect() as conn:
                barrier.wait(timeout=15)
                try:
                    return conn.execute(statement, parameters).fetchone()[0]
                except psycopg.Error as error:
                    if expected_rejection is None or expected_rejection not in str(error):
                        raise
                    return None

        with ThreadPoolExecutor(max_workers=len(calls)) as executor:
            return list(executor.map(invoke, calls))

    with connect() as conn:
        for file in (
            Path(__file__).with_name("nbp_pricing_fixture.sql"),
            SQL / "20261206_tbank_payments.sql",
            SQL / "20261229_nbp_pricing.sql",
            SQL / "20261229_nbp_tbank.sql",
        ):
            conn.execute(file.read_text(encoding="utf8"))
        conn.execute("insert into public.test_balance values (701, 3)")
        pack_id = uuid4()
        conn.execute(
            """insert into public.nabex_tbank_orders
               (id, terminal_key, bank_payment_id, user_id, amount_kopecks, tokens, nbp_1k_pack)
               values (%s, 'staging', 'test-1', 701, 4970, 0, true)""",
            (pack_id,),
        )

    apply = "select public.nabex_apply_nbp_tbank_pack(%s,%s,%s,%s,%s)"
    paid = (pack_id, "staging", "test-1", 4970, False)
    confirmed = simultaneous([(apply, paid, None)] * 5)
    assert sum(row["changed"] for row in confirmed) == 1, confirmed

    charge = "select public.nabex_nbp_charge(%s,%s,%s)"
    claim = "select public.nabex_nbp_claim(%s,%s,%s)"
    refund = "select public.nabex_nbp_refund(%s,%s)"
    pack_uses = [uuid4() for _ in range(15)]
    uses = simultaneous([(charge, (701, request, "1K"), "NBP_NO_AVAILABLE_1K_IMAGE") for request in pack_uses])
    assert uses.count(True) == 10 and uses.count(None) == 5, uses
    assert value("select used_images from nbp_pricing.packs where order_id=%s", pack_id) == 10

    completed = pack_uses[uses.index(True)]
    claims = simultaneous([(claim, (701, completed, "1K"), None)] * 5)
    assert claims.count(True) == 1, claims
    repeat = simultaneous([(refund, (701, completed), None)] * 5)
    assert repeat.count(True) == 1, repeat
    assert value("select used_images from nbp_pricing.packs where order_id=%s", pack_id) == 9

    canceled = simultaneous([(apply, (pack_id, "staging", "test-1", 4970, True), None)] * 5)
    assert sum(row["changed"] for row in canceled) == 1, canceled
    assert value(apply, *paid) == {"ok": True, "changed": False, "status": "refunded"}

    early_refund = uuid4()
    with connect() as conn:
        conn.execute(
            """insert into public.nabex_tbank_orders
               (id, terminal_key, bank_payment_id, user_id, amount_kopecks, tokens, nbp_1k_pack)
               values (%s, 'staging', 'test-2', 701, 4970, 0, true)""",
            (early_refund,),
        )
    proof = (early_refund, "staging", "test-2", 4970)
    assert value(apply, *proof, True) == {"ok": True, "changed": True, "status": "refunded"}
    assert value(apply, *proof, False) == {"ok": True, "changed": False, "status": "refunded"}
    assert value("select count(*) from nbp_pricing.packs where order_id=%s", early_refund) == 0
    for request, used in zip(pack_uses, uses):
        if used:
            if request == completed:
                assert value(claim, 701, request, "1K") is False
            else:
                result = simultaneous([(claim, (701, request, "1K"), "NBP_PACK_REVOKED")])
                assert result == [None], result

    fractional_uses = [uuid4() for _ in range(8)]
    spent = simultaneous([
        (charge, (701, request, "2K"), "NBP_TOKEN_BALANCE_CHANGE_REJECTED")
        for request in fractional_uses
    ])
    assert spent.count(True) == 5 and spent.count(None) == 3, spent
    assert value("select tokens from public.test_balance where user_id=701") == 0
    assert value("select tenths from nbp_pricing.remainders where user_id=701") == 0

    returned_request = fractional_uses[spent.index(True)]
    repeated = simultaneous([(refund, (701, returned_request), None)] * 5)
    assert repeated.count(True) == 1, repeated
    assert value("select tenths from nbp_pricing.remainders where user_id=701") == 6

    print("PASS: PostgreSQL concurrent confirmation, 10/15 pack uses, one claim, one refund, 5/8 2K charges and claim rejection after pack cancellation.")

    with connect() as conn:
        conn.execute("insert into public.test_balance values (702, 1), (703, 1)")
        conn.execute("insert into public.workspace_accounts (id) values (703)")
    old, workspace, linked = uuid4(), uuid4(), uuid4()
    assert value(charge, 702, old, "2K") is True
    assert value(charge, 703, workspace, "2K") is True
    with connect() as conn:
        conn.execute("update public.workspace_accounts set telegram_user_id=702 where id=703")
    assert value(charge, 703, linked, "2K") is True
    assert value("select tenths from nbp_pricing.remainders where user_id=702") == 0
    assert value("select tenths from nbp_pricing.remainders where user_id=703") == 2
    assert value(refund, 702, old) is True
    assert value(refund, 702, old) is False
    assert value("select tenths from nbp_pricing.remainders where user_id=703") == 8
    assert value("select tenths from nbp_pricing.remainders where user_id=702") == 0
    print("PASS: late refund follows linked Telegram balance into Workspace.")


if __name__ == "__main__":
    verify()
