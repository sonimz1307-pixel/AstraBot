"""Exercise draft access using the local schema snapshot and a disposable PostgreSQL."""
from pathlib import Path
from uuid import uuid4
import importlib.util
import shutil
import socket
import subprocess
import os
import tempfile
import time

import psycopg

SAVE = """SELECT nabex_trend_save(%s, NULL, 'video',
          '{"title":"Local PostgreSQL draft"}', NULL, NULL, NULL, NULL, NULL)"""


def prepare(conn):
    fixtures = Path(__file__).parent / "fixtures/workshop_drafts"
    conn.execute((fixtures / "before.sql").read_text(encoding="utf8"))
    conn.execute((fixtures / "open_signed_in_drafts.sql").read_text(encoding="utf8"))
    conn.execute("""INSERT INTO trend_settings(singleton,config) VALUES
                 (true,'{"marketplace_enabled":true,"creation_enabled":false,"draft_creator_id":"31999"}')""")
    conn.execute("INSERT INTO trend_creators(user_id,status) VALUES (31001,'active'),(31002,'suspended')")


def check(dsn):
    check_wan3_guards(dsn)
    check_author_token_rewards(dsn)
    check_catalog_bundle(dsn)
    with psycopg.connect(dsn, autocommit=True) as conn:
        prepare(conn)
        draft = conn.execute(SAVE, (31001,)).fetchone()[0]
    with psycopg.connect(dsn, autocommit=True) as conn:
        cards = conn.execute("SELECT * FROM nabex_trend_creator_cards(31001)").fetchall()
        assert [card["id"] for card, in cards] == [draft["id"]]
        detail = conn.execute("SELECT title,status FROM trends WHERE creator_id=31001 AND id=%s",
                              (cards[0][0]["id"],)).fetchone()
        assert detail == ("Local PostgreSQL draft", "draft"), detail
        try:
            conn.execute(SAVE, (31002,))
        except psycopg.errors.RaiseException as error:
            assert error.diag.message_primary == "TREND_FORBIDDEN", error
        else:
            raise AssertionError("Suspended author saved a draft")
        assert conn.execute("SELECT count(*) FROM trends").fetchone() == (1,)
        print("PostgreSQL", conn.info.server_version, "draft reopened; suspended author: TREND_FORBIDDEN", flush=True)


def check_catalog_bundle(dsn):
    fixtures = Path(__file__).parent / "fixtures/workshop_drafts"
    migration_path = Path(__file__).resolve().parents[1] / "sql/workshop_catalog_bundle.sql"
    migration = migration_path.read_text(encoding="utf-8").strip().removeprefix("BEGIN;").removesuffix("COMMIT;")
    photo, video, hidden, deleted = (str(uuid4()) for _ in range(4))
    photo_version, video_version, preview, cover = (str(uuid4()) for _ in range(4))
    fetch = "SELECT public.nabex_trend_catalog_bundle(%s,%s,%s,%s,%s,%s,%s::uuid[],%s::uuid[])"
    with psycopg.connect(dsn) as conn, conn.transaction(force_rollback=True):
        conn.execute((fixtures / "before.sql").read_text(encoding="utf-8"))
        conn.execute((fixtures / "catalog.sql").read_text(encoding="utf-8"))
        conn.execute(migration)
        conn.execute(
            """INSERT INTO trend_settings(config) VALUES ('{"marketplace_enabled":true}');
               INSERT INTO trend_creators(user_id,display_name) VALUES (1,'Fixture author');
               INSERT INTO trend_enabled_models(model_key,enabled,media_type)
                   VALUES ('gpt_image_2_kie',true,'photo'),('wan3',false,'video');"""
        )
        conn.execute(
            """INSERT INTO trends(id,creator_id,slug,type,title,category,status,current_version_id,likes_count,video_cover_asset_id,deleted_at)
               VALUES (%s,1,'photo','photo','Photo 100%%','portrait','published',%s,3,NULL,NULL),
                      (%s,1,'video','video','Video','motion','published',%s,7,%s,NULL),
                      (%s,1,'hidden','photo','Hidden','portrait','hidden',%s,0,NULL,NULL),
                      (%s,1,'deleted','photo','Deleted','portrait','published',%s,0,NULL,now())""",
            (photo, photo_version, video, video_version, cover, hidden, photo_version, deleted, photo_version),
        )
        conn.execute(
            """INSERT INTO trend_versions(id,trend_id,version_number,model_key,recipe_json,recipe_hash,preview_asset_id,status)
               VALUES (%s,%s,1,'gpt_image_2_kie','{"settings":{"resolution":"2K"}}','photo-hash',%s,'published'),
                      (%s,%s,1,'wan3','{}','video-hash',NULL,'published')""",
            (photo_version, photo, preview, video_version, video),
        )
        conn.execute("UPDATE trend_versions SET launch_review_required=true WHERE id=%s", (video_version,))
        conn.execute(
            """INSERT INTO trend_assets(id,owner_id,trend_id,kind,result_type,bucket,storage_key,content_type,size_bytes,sha256)
               VALUES (%s,1,%s,'preview','image','trend-public','preview.webp','image/webp',1,'fixture'),
                      (%s,1,%s,'cover','image','trend-public','cover.webp','image/webp',1,'fixture')""",
            (preview, photo, cover, video),
        )
        conn.execute(
            """INSERT INTO trend_input_slots(trend_version_id,position,input_type,required,min_files,max_files)
               VALUES (%s,0,'image',true,1,1),(%s,1,'image',true,1,1)""", (photo_version, photo_version),
        )
        signature = "public.nabex_trend_catalog_bundle(text,text,text,text,integer,integer,uuid[],uuid[])"
        for role, allowed in (("anon", False), ("authenticated", False), ("service_role", True)):
            assert conn.execute("SELECT has_function_privilege(%s,%s,'EXECUTE')", (role, signature)).fetchone() == (allowed,)
        conn.execute("SET LOCAL ROLE service_role")
        bundle, = conn.execute(fetch, ("", "loved", "", "", 0, 24, None, [photo])).fetchone()
        assert [row["id"] for row in bundle["trends"]] == [video, photo]
        assert bundle["settings"] == {"marketplace_enabled": True}
        versions = {row["id"]: row for row in bundle["versions"]}
        assert versions[photo_version]["recipe_json"] == {"settings": {"resolution": "2K"}}
        assert versions[video_version]["launch_review_required"] is True
        assert {row["model_key"]: row["enabled"] for row in bundle["models"]} == {"gpt_image_2_kie": True, "wan3": False}
        assert {row["id"] for row in bundle["assets"]} == {preview, cover}
        assert [row["user_id"] for row in bundle["creators"]] == [1]
        assert sorted((slot["position"], slot["min_files"]) for slot in bundle["slots"]) == [(0, 1), (1, 1)]

        filtered, = conn.execute(fetch, ("photo", "loved", "100%", "portrait", 0, 1, None, [])).fetchone()
        assert [row["id"] for row in filtered["trends"]] == [photo]
        assert filtered["slots"] == []
        page, = conn.execute(fetch, ("", "loved", "", "", 1, 1, None, [])).fetchone()
        assert [row["id"] for row in page["trends"]] == [photo]
        collection, = conn.execute(fetch, ("photo", "loved", "", "", 0, 24, [video, photo, hidden, deleted], [photo])).fetchone()
        assert [row["id"] for row in collection["trends"]] == [photo]
        assert len(collection["slots"]) == 2
    print("PostgreSQL: one catalog bundle preserves ranking, filters, publication, price and launch inputs", flush=True)


def check_wan3_guards(dsn):
    # Run against an empty test DB and roll back the test table before loading the draft fixture.
    cards = ("2f5f2c11-6f38-4ae1-ba77-28a040833b8e", "2a835a67-bdd3-4081-9e21-2a9e33d1c258",
             "de426c14-c2d8-40d3-a6b3-8eed0bd59d16")
    sql_dir = Path(__file__).resolve().parents[1] / "sql"
    insert = "INSERT INTO public.trend_runs VALUES (%s, %s, false, %s)"
    with psycopg.connect(dsn) as conn, conn.transaction(force_rollback=True):
        conn.execute("CREATE TABLE public.trend_runs(buyer_user_id bigint, trend_id uuid, is_test boolean, status text)")
        for filename in ("workshop_wan3_active_guard.sql", "workshop_wan3_meeting_active_guard.sql"):
            conn.execute((sql_dir / filename).read_text(encoding="utf8"))
        for card in cards:
            for state in ("reserved", "submitting", "queued", "running", "needs_reconciliation"):
                conn.execute(insert, (11, card, state))
                try:
                    with conn.transaction():
                        conn.execute(insert, (11, card, "reserved"))
                except psycopg.errors.UniqueViolation as exc:
                    assert exc.diag.constraint_name.startswith("workshop_wan3_active_buyer_card")
                else:
                    raise AssertionError(f"Duplicate accepted for {card} in {state}")
                conn.execute("UPDATE public.trend_runs SET status='completed' WHERE buyer_user_id=11 AND trend_id=%s", (card,))
            conn.execute(insert, (11, card, "reserved"))
            conn.execute(insert, (12, card, "reserved"))
    print("PostgreSQL: three Wan3 cards reject duplicate active buyer runs", flush=True)


def check_author_token_rewards(dsn):
    sql_dir = Path(__file__).resolve().parents[1] / "sql"
    migration, summary_migration = (
        (sql_dir / name).read_text(encoding="utf-8").strip().removeprefix("BEGIN;").removesuffix("COMMIT;")
        for name in ("workshop_author_token_rewards.sql", "workshop_author_token_summary.sql")
    )
    with psycopg.connect(dsn) as conn, conn.transaction(force_rollback=True):
        conn.execute("""
            DO $roles$
            DECLARE role_name text;
            BEGIN
                FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
                        EXECUTE format('CREATE ROLE %I', role_name);
                    END IF;
                END LOOP;
            END $roles$;
            CREATE TABLE trend_settings(singleton boolean, config jsonb);
            INSERT INTO trend_settings VALUES (true, '{}');
            CREATE TABLE workspace_accounts (id bigint PRIMARY KEY, telegram_user_id bigint UNIQUE);
            INSERT INTO workspace_accounts VALUES (31001, 31999);
            CREATE TABLE trend_runs (
                id uuid PRIMARY KEY, trend_id uuid, buyer_user_id bigint, creator_id bigint,
                is_test boolean, total_tokens integer, status text
            );
            CREATE TABLE bot_user_balance (
                telegram_user_id bigint PRIMARY KEY, balance_tokens bigint NOT NULL DEFAULT 0,
                eligible_cash_tokens bigint NOT NULL DEFAULT 0, updated_at timestamptz
            );
            INSERT INTO bot_user_balance VALUES (31001, 5, 5, now());
            CREATE TABLE bot_balance_ledger (
                id uuid PRIMARY KEY, telegram_user_id bigint, delta_tokens bigint, reason text, ref_id uuid, meta jsonb
            );
            CREATE FUNCTION nabex_trend_canonical_user(bigint) RETURNS bigint LANGUAGE sql
            AS $$ SELECT CASE WHEN $1 = 31999 THEN 31001 ELSE $1 END $$;
        """)
        conn.execute(migration)
        conn.execute(migration)
        conn.execute(summary_migration)
        assert not conn.execute(
            "SELECT has_table_privilege('authenticated', 'public.workshop_author_token_rewards', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute("""
            SELECT has_function_privilege('anon', 'nabex_trend_author_token_summary(bigint)', 'EXECUTE'),
                   has_function_privilege('authenticated', 'nabex_trend_author_token_summary(bigint)', 'EXECUTE'),
                   has_function_privilege('service_role', 'nabex_trend_author_token_summary(bigint)', 'EXECUTE')
        """).fetchone() == (False, False, True)
        trend_id = uuid4()

        def purchase(price, buyer=31002, *, is_test=False):
            run_id = uuid4()
            conn.execute(
                "INSERT INTO trend_runs(id,trend_id,buyer_user_id,creator_id,is_test,total_tokens,status)"
                " VALUES (%s,%s,%s,31001,%s,%s,'reserved')",
                (run_id, trend_id, buyer, is_test, price),
            )
            return run_id

        def set_status(run_id, status):
            conn.execute("UPDATE trend_runs SET status=%s WHERE id=%s", (status, run_id))

        def balance():
            return conn.execute(
                "SELECT balance_tokens, eligible_cash_tokens FROM bot_user_balance WHERE telegram_user_id=31001"
            ).fetchone()

        def summary(owner):
            return conn.execute("SELECT nabex_trend_author_token_summary(%s)", (owner,)).fetchone()[0]

        before_enable = purchase(20)
        conn.execute("""UPDATE trend_settings SET config='{"author_token_rewards_enabled":true}'""")
        with conn.transaction(force_rollback=True):
            try:
                with conn.transaction():
                    conn.execute("""UPDATE trend_settings SET config=config||'{"rewards_enabled":true}'::jsonb""")
            except psycopg.errors.CheckViolation:
                pass
            else:
                raise AssertionError("Both author reward modes were enabled")
        for run_id in (before_enable, purchase(20, buyer=31999), purchase(20, is_test=True)):
            set_status(run_id, "completed")
        set_status(purchase(20), "refunded")
        assert balance() == (5, 5)
        assert conn.execute("SELECT count(*) FROM workshop_author_token_rewards").fetchone() == (0,)
        assert summary(31001) == {"credited_tokens": 0, "pending_tenths": 0}

        for index, expected in enumerate((5, 5, 5, 5, 6), 1):
            set_status(purchase(2), "completed")
            assert balance() == (expected, 5)
            assert summary(31001) == {"credited_tokens": expected - 5, "pending_tenths": (2 * index) % 10}
        with conn.transaction(force_rollback=True):
            conn.execute("INSERT INTO workshop_author_token_balances VALUES (31999, 2)")
            conn.execute("SET LOCAL ROLE service_role")
            assert summary(31999) == summary(31001) == {"credited_tokens": 1, "pending_tenths": 2}
            assert summary(31002) == {"credited_tokens": 0, "pending_tenths": 0}
        refunded = purchase(20)
        set_status(refunded, "completed")
        set_status(refunded, "completed")
        assert balance() == (8, 5)
        set_status(purchase(10), "completed")
        assert balance() == (9, 5)
        set_status(refunded, "refunded")
        set_status(refunded, "refunded")
        for expected in (9, 9, 10):
            set_status(purchase(10), "completed")
            assert balance() == (expected, 5)
        assert conn.execute(
            "SELECT count(*), sum(delta_tokens) FROM bot_balance_ledger WHERE reason='trend_author_token_reward'"
        ).fetchone() == (4, 5)
        assert conn.execute(
            "SELECT pending_tenths FROM workshop_author_token_balances WHERE creator_id=31001"
        ).fetchone() == (0,)
        assert summary(31001) == {"credited_tokens": 5, "pending_tenths": 0}
    print("PostgreSQL: author token rewards, fractional carry, and idempotent refunds verified", flush=True)


def main():
    port = os.getenv("WORKSHOP_TEST_PG_PORT")
    if port:
        check(f"host=127.0.0.1 port={int(port)} user=workshop_test password=workshop_test dbname=workshop_test connect_timeout=5")
        return
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        binaries = shutil.copytree(Path(importlib.util.find_spec("pgserver").origin).parent / "pginstall", directory / "pginstall") / "bin"
        # Use paths relative to the disposable directory so initdb does not
        # need to traverse user-profile directories on Windows.
        data = "db"
        def pg(tool, *args):
            subprocess.run(
                [binaries / (tool + (".exe" if os.name == "nt" else "")), *args],
                cwd=directory, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        pg("initdb", "-D", data, "-U", "test", "-A", "trust", "--no-locale", "-E", "UTF8")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        dsn = f"host=127.0.0.1 port={port} user=test dbname=postgres connect_timeout=2"
        log_path = directory / "pg.log"
        # Running postgres directly also works where Windows denies pg_ctl's
        # attempt to create a separate restricted token for the child.
        with log_path.open("wb") as log:
            server = subprocess.Popen(
                [binaries / ("postgres.exe" if os.name == "nt" else "postgres"),
                 "-D", data, "-h", "127.0.0.1", "-p", str(port)],
                cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        with psycopg.connect(dsn) as conn:
                            active_directory, = conn.execute("SHOW data_directory").fetchone()
                        if Path(active_directory).resolve() != (directory / data).resolve():
                            raise RuntimeError("Unexpected PostgreSQL cluster on the selected test port")
                        break
                    except psycopg.OperationalError:
                        if server.poll() is not None or time.monotonic() >= deadline:
                            raise RuntimeError(log_path.read_text(errors="replace"))
                        time.sleep(0.2)
                check(dsn)
            finally:
                if server.poll() is None:
                    try:
                        pg("pg_ctl", "-D", data, "-m", "fast", "-w", "-t", "10", "stop")
                        server.wait(timeout=10)
                    except subprocess.SubprocessError:
                        if server.poll() is None:
                            server.terminate()
                            server.wait(timeout=10)


if __name__ == "__main__":
    main()
