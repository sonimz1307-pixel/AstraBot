"""Exercise draft access using the local schema snapshot and a disposable PostgreSQL."""
from pathlib import Path
import importlib.util
import shutil
import socket
import subprocess
import os
import tempfile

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


def main():
    port = os.getenv("WORKSHOP_TEST_PG_PORT")
    if port:
        check(f"host=127.0.0.1 port={int(port)} user=workshop_test password=workshop_test dbname=workshop_test connect_timeout=5")
        return
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        binaries = shutil.copytree(Path(importlib.util.find_spec("pgserver").origin).parent / "pginstall", directory / "pginstall") / "bin"
        data = directory / "db"
        def pg(tool, *args):
            subprocess.run([binaries / (tool + (".exe" if os.name == "nt" else "")), *args], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pg("initdb", "-D", data, "-U", "test", "-A", "trust", "--no-locale", "-E", "UTF8")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        pg("pg_ctl", "-D", data, "-l", directory / "pg.log", "-o", f"-h 127.0.0.1 -p {port}", "-w", "start")
        try:
            check(f"host=127.0.0.1 port={port} user=test dbname=postgres connect_timeout=5")
        finally:
            pg("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    main()
