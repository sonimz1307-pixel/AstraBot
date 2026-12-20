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
    amount bigint NOT NULL CHECK (amount > 0),
    destination text NOT NULL,
    payout_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','processing','paid','rejected')),
    PRIMARY KEY (partner,payout_id)
);
CREATE UNIQUE INDEX one_active_payout ON payout_race_fixture.requests
    (partner,amount,destination) WHERE status IN ('pending','processing');
CREATE TABLE payout_race_fixture.request_keys (
    partner bigint NOT NULL, request_key text NOT NULL, payout_id uuid NOT NULL,
    PRIMARY KEY (partner,request_key),
    FOREIGN KEY (partner,payout_id) REFERENCES payout_race_fixture.requests(partner,payout_id)
);
INSERT INTO payout_race_fixture.balances(partner, available)
VALUES (1, 150000), (2, 150000), (3, 150000), (4, 150000), (5, 300000), (6, 300000), (7, 300000), (8, 300000);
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
                SELECT amount,destination,payout_id FROM payout_race_fixture.request_keys
                  JOIN payout_race_fixture.requests USING (partner,payout_id)
                 WHERE partner=%s AND request_key=%s
            """, (partner, key)).fetchone()
            if prior:
                if prior[:2] != (amount, destination):
                    return "conflict", None
                return "replay", prior[2]
            def bind(payout_id):
                conn.execute("""
                    INSERT INTO payout_race_fixture.request_keys(partner,request_key,payout_id)
                    VALUES (%s,%s,%s)
                """, (partner, key, payout_id))

            active = conn.execute("""
                SELECT payout_id FROM payout_race_fixture.requests
                 WHERE partner=%s AND amount=%s AND destination=%s
                   AND status IN ('pending','processing') FOR UPDATE
            """, (partner, amount, destination)).fetchone()
            if active:
                # Bind the second device's key too. Its late replay must not
                # reserve funds again after the first payout has completed.
                bind(active[0])
                return "replay", active[0]
            changed = conn.execute("""
                UPDATE payout_race_fixture.balances
                   SET available=available-%s,reserved=reserved+%s
                 WHERE partner=%s AND available >= %s
                RETURNING partner
            """, (amount, amount, partner, amount)).fetchone()
            if not changed:
                return "insufficient", None
            payout = conn.execute("""
                INSERT INTO payout_race_fixture.requests(partner,amount,destination)
                VALUES (%s,%s,%s) RETURNING payout_id
            """, (partner, amount, destination)).fetchone()[0]
            bind(payout)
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

    def race(partner, keys, *, distinct=False):
        gate = Barrier(len(keys))
        with ThreadPoolExecutor(len(keys)) as pool:
            return list(pool.map(lambda key: reserve(
                partner, key, destination=key if distinct else 'test-A', gate=gate), keys))

    same = race(1, ["shared"] * 4)
    assert sorted(status for status, _ in same) == ["created", "replay", "replay", "replay"], same
    assert len({pid for _, pid in same}) == 1
    assert reserve(1, "shared", 100000) == ("conflict", None)
    assert reserve(1, "shared", destination="test-B") == ("conflict", None)
    audit(1)

    different = race(2, ["a", "b", "c", "d"], distinct=True)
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

    def snapshot(partner):
        return db.execute("""
            SELECT available,reserved,
                   (SELECT count(*) FROM payout_race_fixture.requests WHERE partner=%s)
              FROM payout_race_fixture.balances WHERE partner=%s
        """, (partner, partner)).fetchone()

    for partner, terminal in ((5, "paid"), (6, "rejected")):
        keys = ["device-a", "device-b", "device-c", "device-d"]
        outcomes = race(partner, keys)
        assert sorted(s for s, _ in outcomes) == ["created", "replay", "replay", "replay"]
        original = outcomes[0][1]
        assert all(pid == original for _, pid in outcomes)
        assert snapshot(partner) == (150000, 150000, 1)
        db.execute("""
            UPDATE payout_race_fixture.requests SET status='processing' WHERE payout_id=%s
        """, (original,))
        assert reserve(partner, "later") == ("replay", original)
        assert reserve(partner, "later", destination="test-B") == ("conflict", None)
        released = 150000 if terminal == "rejected" else 0
        with db.transaction():
            db.execute("""
                UPDATE payout_race_fixture.balances
                   SET reserved=reserved-150000,available=available+%s WHERE partner=%s
            """, (released, partner))
            db.execute("""
                UPDATE payout_race_fixture.requests SET status=%s WHERE payout_id=%s
            """, (terminal, original))
        for key in keys + ["later"]:
            assert reserve(partner, key) == ("replay", original)
        assert snapshot(partner) == (150000 + released, 0, 1)
        status, next_id = reserve(partner, "new-intent")
        assert status == "created" and next_id != original
        assert reserve(partner, "later") == ("replay", original)
        assert snapshot(partner) == (released, 150000, 2)

    # Legitimate requests to independent destinations must not be merged.
    independent = race(7, ["test-A", "test-B"], distinct=True)
    assert all(status == "created" for status, _ in independent)
    assert len({pid for _, pid in independent}) == 2
    assert snapshot(7) == (0, 300000, 2)
    assert reserve(8, "amount-a", 120000)[0] == "created"
    assert reserve(8, "amount-b", 180000)[0] == "created"
    assert snapshot(8) == (0, 300000, 2)
    print("PASS offline payout model: four devices, one active reserve, paid/rejected late retries, independent destinations")
