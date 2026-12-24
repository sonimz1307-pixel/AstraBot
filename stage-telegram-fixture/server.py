"""Isolated Telegram billing fixture. No production database or AI clients."""
import hmac
import json
import os
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

CASES = {
    "/fable": ("Claude Fable 5", 2),
    "/fable_file": ("Claude Fable 5 с файлом", 3),
    "/veo_relax": ("Veo Fast Relax, Nexus", 0),
    "/veo_relax_pulse": ("Veo Fast Relax, Pulse", 4),
    "/midjourney_4k": ("Midjourney V7 4K, обычный режим", 1),
}
START_BALANCE = 30
SCHEMA = """CREATE TABLE IF NOT EXISTS stub_queue (
    update_id INTEGER PRIMARY KEY, chat INTEGER NOT NULL,
    label TEXT NOT NULL, debit INTEGER NOT NULL, balance INTEGER NOT NULL
)"""


def record(db, update_id, chat, case):
    label, cost = CASES[case]
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute(SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute(
            "SELECT chat,label,debit,balance FROM stub_queue WHERE update_id=?", (update_id,)
        ).fetchone()
        if prior:
            if prior[0] != chat:
                raise ValueError("Update does not match the fixture chat")
            conn.commit()
            return prior[1:]
        spent = conn.execute(
            "SELECT COALESCE(SUM(debit),0) FROM stub_queue WHERE chat=?", (chat,)
        ).fetchone()[0]
        balance = START_BALANCE - spent
        if balance < cost:
            conn.commit()
            return None
        result = label, cost, balance - cost
        conn.execute("INSERT INTO stub_queue VALUES (?,?,?,?,?)", (update_id, chat, *result))
        conn.commit()
        return result


def telegram(token, method, payload):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=9) as response:
            result = json.load(response)
        if result.get("ok"):
            return result["result"]
    except (OSError, ValueError, KeyError):
        pass
    raise RuntimeError("Telegram request failed")


def main():
    token = os.environ["STAGING_TELEGRAM_BOT_TOKEN"]
    secret = os.environ["STAGING_WEBHOOK_SECRET"]
    allowed_chat = int(os.environ["STAGING_TELEGRAM_CHAT_ID"])
    allowed_user = int(os.environ["STAGING_TELEGRAM_USER_ID"])
    db = os.getenv("STAGING_FIXTURE_DB", "/tmp/nabex-stage-fixture.sqlite3")
    if len(secret) < 32 or not secret.isascii():
        raise SystemExit("Missing a strong staging webhook secret")
    if telegram(token, "getMe", {}).get("username", "").lower() != "nabexstagebot":
        raise SystemExit("Unexpected Telegram bot. Startup refused.")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.respond(200 if self.path == "/healthz" else 404)

        def respond(self, status):
            self.send_response(status)
            self.end_headers()

        def do_POST(self):
            if self.path != "/webhook":
                return self.respond(404)
            header = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not hmac.compare_digest(header.encode(), secret.encode()):
                return self.respond(403)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 32768:
                    return self.respond(400)
                data = json.loads(self.rfile.read(length))
                message = data.get("message") or {}
                chat = message.get("chat", {}).get("id")
                user = message.get("from", {}).get("id")
                if chat != allowed_chat or user != allowed_user:
                    return self.respond(200)
                parts = str(message.get("text") or "").split()
                command = parts[0].split("@", 1)[0] if parts else ""
                if command not in CASES:
                    return self.respond(200)
                update_id = data["update_id"]
                if type(update_id) is not int:
                    return self.respond(400)
                result = record(db, update_id, chat, command)
                if result is None:
                    reply = "Тестовый баланс исчерпан."
                else:
                    label, debit, balance = result
                    reply = f"STAGING · {label}\nТестовое списание — {debit}\nОстаток — {balance}\nЗадание записано в очередь-заглушку."
                telegram(token, "sendMessage", {"chat_id": chat, "text": reply})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return self.respond(400)
            except (RuntimeError, sqlite3.Error):
                return self.respond(503)
            self.respond(200)

    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), Handler).serve_forever()


if __name__ == "__main__":
    main()
