"""Disposable PostgreSQL model only. No deployed RPC, card data or real transfers."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg


FIXTURE = """
CREATE SCHEMA payout_race_fixture;
CREATE TABLE payout_race_fixture.balances (
    partner bigint PRIMARY KEY,
    available bigint NOT NULL CHECK (available >= 0),
    reserved bigint NOT NULL DEFAULT 0 CHECK (reserved >= 0)
);
CREATE TABLE payout_race_fixture.requests (
    partner bigint REFERENCES payout_race_fixture.balances,
    request_key text NOT NULL,
    amount bigint NOT NULL CHECK (amount > 0),
    destination text NOT NULL,
    payout_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    PRIMARY KEY (partner, request_key)
);
INSERT INTO payout_race_fixture.balances(partner, available)
VALUES (1, 150000), (2, 150000), (3, 150000), (4, 150000), (5, 150000);
"""


def check_payout_races(db, dsn):
    # Invoked only by the disposable partner-credit test runner. Amounts in kopecks.
    db.execute(FIXTURE)

    def reserve(partner, key, amount=150000, destination="test-A", *, fail=False, gate=None):
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            if gate:
                gate.wait(timeout=10)
            # Serialize by partner even when the devices generated different keys.
            conn.execute("""
                SELECT partner FROM payout_race_fixture.balances
                 WHERE partner=%s FOR UPDATE
            """, (partner,)).fetchone()
            prior = conn.execute("""
                SELECT amount,destination,payout_id FROM payout_race_fixture.requests
                 WHERE partner=%s AND request_key=%s
            """, (partner, key)).fetchone()
            if prior:
                if prior[:2] != (amount, destination):
                    return "conflict", None
                return "replay", prior[2]
            changed = conn.execute("""
                UPDATE payout_race_fixture.balances
                   SET available=available-%s,reserved=reserved+%s
                 WHERE partner=%s AND available >= %s
                RETURNING partner
            """, (amount, amount, partner, amount)).fetchone()
            if not changed:
                return "insufficient", None
            payout = conn.execute("""
                INSERT INTO payout_race_fixture.requests(partner,request_key,amount,destination)
                VALUES (%s,%s,%s,%s) RETURNING payout_id
            """, (partner, key, amount, destination)).fetchone()[0]
            if fail:
                raise RuntimeError("fixture failure before commit")
            return "created", payout

    def audit(partner, expected_count=1):
        row = db.execute("""
            SELECT available,reserved,
                   (SELECT count(*) FROM payout_race_fixture.requests WHERE partner=%s),
                   (SELECT coalesce(sum(amount),0) FROM payout_race_fixture.requests WHERE partner=%s)
              FROM payout_race_fixture.balances WHERE partner=%s
        """, (partner, partner, partner)).fetchone()
        assert row == (150000*(1-expected_count), 150000*expected_count,
                       expected_count, 150000*expected_count), row

    def race(partner, keys):
        gate = Barrier(len(keys))
        with ThreadPoolExecutor(len(keys)) as pool:
            return list(pool.map(lambda key: reserve(partner, key, gate=gate), keys))

    same = race(1, ["shared"] * 4)
    assert sorted(status for status, _ in same) == ["created", "replay", "replay", "replay"], same
    assert len({pid for _, pid in same}) == 1
    assert reserve(1, "shared", 100000) == ("conflict", None)
    assert reserve(1, "shared", destination="test-B") == ("conflict", None)
    audit(1)

    different = race(2, ["a", "b", "c", "d"])
    assert sorted(status for status, _ in different) == ["created"] + ["insufficient"] * 3, different
    audit(2)

    status, other = reserve(3, "shared")
    assert status == "created" and other != same[0][1]
    audit(3)
    try:
        reserve(4, "retry", fail=True)
    except RuntimeError as exc:
        assert str(exc) == "fixture failure before commit"
    else:
        raise AssertionError("failure was not injected")
    audit(4, 0)
    assert reserve(4, "retry")[0] == "created"
    audit(4)

    # Different keys do not identify duplicate intent when funds cover both.
    assert reserve(5, "device-a", 75000)[0] == "created"
    assert reserve(5, "device-b", 75000)[0] == "created"
    assert db.execute("""
        SELECT available,reserved FROM payout_race_fixture.balances WHERE partner=5
    """).fetchone() == (0, 150000)
    print("PASS offline payout model: same key, independent keys, conflicts, isolation, rollback, sufficient funds")
